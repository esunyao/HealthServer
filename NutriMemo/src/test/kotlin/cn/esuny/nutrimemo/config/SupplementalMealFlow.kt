package cn.esuny.nutrimemo.config

import cn.esuny.nutrimemo.handler.BusinessException
import cn.esuny.nutrimemo.identity.AuthenticatedUser
import cn.esuny.nutrimemo.integration.NutriIntegrationProperties
import cn.esuny.nutrimemo.integration.NutriOutboxPublisher
import cn.esuny.nutrimemo.model.CaptureImagePresignRequest
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.NutriService
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import io.mockk.every
import io.mockk.mockk
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DataSourceTransactionManager
import org.springframework.kafka.core.KafkaTemplate
import org.springframework.kafka.support.SendResult
import org.springframework.transaction.support.TransactionTemplate
import software.amazon.awssdk.services.s3.S3Client
import software.amazon.awssdk.services.s3.model.HeadObjectRequest
import software.amazon.awssdk.services.s3.model.HeadObjectResponse
import software.amazon.awssdk.services.s3.presigner.S3Presigner
import software.amazon.awssdk.services.s3.presigner.model.PutObjectPresignRequest
import java.net.URI
import java.util.UUID
import java.util.concurrent.CompletableFuture
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNotEquals

internal fun verifySupplementalMealFlow(jdbc: JdbcTemplate) {
    val user = AuthenticatedUser(UUID.randomUUID())
    val session = UUID.randomUUID()
    val meal = 74L
    jdbc.update("""INSERT INTO nutri.meal_capture_sessions(capture_session_id,user_id,client_request_id,status,timezone,expires_at)
        VALUES(?,?,?,'failed','UTC',now() - interval '2 days')""", session, user.userId, UUID.randomUUID())
    jdbc.update("""INSERT INTO nutri.meal_records(meal_id,capture_session_id,user_id,meal_type,consumed_at,timezone,local_date,analysis_status)
        VALUES(?,?,?,'lunch',now(),'UTC',current_date,'failed')""", meal, session, user.userId)
    jdbc.update("""INSERT INTO nutri.meal_capture_images(image_id,capture_session_id,slot_no,bucket,object_key,content_type,content_length,status,ai_detected_stage,confirmed_at,deleted_at)
        VALUES(75,?,1,'test','initial-75','image/jpeg',100,'confirmed','before_meal',now(),NULL),
              (76,?,2,'test','deleted-76','image/jpeg',100,'deleted','after_meal',now(),now())""", session, session)
    val tx = TransactionTemplate(DataSourceTransactionManager(requireNotNull(jdbc.dataSource)))
    val repository = NutriRepository(jdbc)
    val s3 = mockk<S3Client>()
    val presigner = mockk<S3Presigner>()
    every { presigner.presignPutObject(any<PutObjectPresignRequest>()) } returns mockk {
        every { url() } returns URI.create("https://upload.example.test/fixture").toURL()
    }
    val request = CaptureImagePresignRequest("supplement.jpg", "image/jpeg", 100)
    val service = NutriService(repository, SnowflakeIdGenerator(), s3, presigner,
        OssProperties("unused", "unused", "unused", "unused", "test"), mockk())
    fun presign() = tx.execute { service.presignMealImage(user, meal, request) }!!.imageId.toLong()
    fun confirm(id: Long) = tx.execute { service.confirmMealImage(user, meal, id) }!!
    fun enqueue() = tx.execute { service.reanalyzeMeal(user, meal) }!!
    fun rejects(code: Int, block: () -> Unit) = assertEquals(code, assertFailsWith<BusinessException> { block() }.code)
    fun head(length: Long) {
        every { s3.headObject(any<HeadObjectRequest>()) } returns HeadObjectResponse.builder()
            .contentType("image/jpeg").contentLength(length).build()
    }
    val kafka = mockk<KafkaTemplate<String, String>>()
    every { kafka.send(any<String>(), any<String>(), any<String>()) } returns
        CompletableFuture.completedFuture(mockk<SendResult<String, String>>())
    val publisher = NutriOutboxPublisher(jdbc, kafka, tx, NutriIntegrationProperties())
    fun mode() = jdbc.queryForObject("""SELECT payload#>>'{payload,analysis_mode}' FROM nutri.integration_outbox
        WHERE aggregate_id=? ORDER BY created_at DESC LIMIT 1""", String::class.java, session)

    rejects(404) { tx.execute { service.presignMealImage(AuthenticatedUser(UUID.randomUUID()), meal, request) } }
    rejects(409) { enqueue() }
    rejects(404) { confirm(99999) }
    val id = presign()
    assertNotEquals(76L, id)
    rejects(409) { enqueue() }
    head(99)
    rejects(400) { confirm(id) }
    head(100)
    val accepted = confirm(id)
    assertEquals(2, accepted.slotNo)
    assertEquals(2, accepted.uploadRound)
    assertEquals(null, accepted.aiDetectedStage)
    assertEquals("queued", enqueue().analysisStatus)
    assertEquals("full_analysis", mode())
    publisher.publishNext()
    assertEquals("analysing", service.meal(user, meal).analysisStatus)
    rejects(409) { presign() }

    jdbc.update("UPDATE nutri.meal_records SET analysis_status='needs_review' WHERE meal_id=?", meal)
    jdbc.update("UPDATE nutri.meal_capture_sessions SET status='needs_review' WHERE capture_session_id=?", session)
    rejects(409) { enqueue() }
    assertEquals(3, confirm(presign()).uploadRound)
    assertEquals("queued", enqueue().analysisStatus)
    assertEquals("full_analysis", mode())
    publisher.publishNext()
    jdbc.update("UPDATE nutri.meal_records SET analysis_status='completed' WHERE meal_id=?", meal)
    jdbc.update("UPDATE nutri.meal_capture_sessions SET status='completed' WHERE capture_session_id=?", session)
    assertEquals(4, confirm(presign()).uploadRound)
    jdbc.update("""INSERT INTO nutri.meal_items(item_id,meal_id,sequence_no,display_name,estimated_weight_g)
        VALUES(77,?,1,'missing weight',NULL)""", meal)
    rejects(409) { enqueue() }
    jdbc.update("UPDATE nutri.meal_items SET estimated_weight_g=125 WHERE item_id=77")
    val original = service.meal(user, meal)
    val queued = enqueue()
    assertEquals("completed", queued.analysisStatus)
    assertEquals("queued", queued.portionRefinementStatus)
    assertEquals("portion_refinement", mode())
    rejects(409) { enqueue() }
    publisher.publishNext()
    val analysing = service.meal(user, meal)
    assertEquals("completed", analysing.analysisStatus)
    assertEquals("completed", repository.session(session, user.userId)!!.status)
    assertEquals("analysing", analysing.portionRefinementStatus)
    assertEquals(original.analysisReport, analysing.analysisReport)
    assertEquals(original.items, analysing.items)
    jdbc.update("UPDATE nutri.meal_records SET portion_refinement_status='failed' WHERE meal_id=?", meal)
    rejects(409) { enqueue() }
    repeat(6) { assertEquals(5, confirm(presign()).uploadRound) }
    rejects(400) { presign() }
    assertEquals(10, service.meal(user, meal).images.size)
}
