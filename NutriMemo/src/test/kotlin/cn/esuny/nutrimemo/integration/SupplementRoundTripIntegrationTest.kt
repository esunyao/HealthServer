package cn.esuny.nutrimemo.integration

import cn.esuny.nutrimemo.config.FlywayConfig
import cn.esuny.nutrimemo.identity.AuthenticatedUser
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.NutriService
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import io.mockk.mockk
import org.junit.jupiter.api.Assumptions.assumeTrue
import org.junit.jupiter.api.Test
import org.slf4j.MDC
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DataSourceTransactionManager
import org.springframework.jdbc.datasource.DriverManagerDataSource
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.ObjectMapper
import java.util.UUID
import kotlin.test.assertEquals
import kotlin.test.assertNotEquals

class SupplementRoundTripIntegrationTest {
    @Test
    fun `separate submissions in the same HTTP trace cannot consume each other's results`() {
        val url = System.getenv("NUTRIMEMO_ROUNDTRIP_TEST_JDBC_URL").orEmpty()
        assumeTrue(url.isNotBlank(), "需要独立的补图链路测试库")
        val source = DriverManagerDataSource(url, System.getenv("NUTRIMEMO_TEST_JDBC_USER") ?: "postgres",
            System.getenv("NUTRIMEMO_TEST_JDBC_PASSWORD").orEmpty())
        val jdbc = JdbcTemplate(source)
        check(jdbc.queryForObject("SELECT to_regnamespace('nutri') IS NULL", Boolean::class.javaObjectType) == true)
        FlywayConfig().flyway(source).migrate()
        val tx = TransactionTemplate(DataSourceTransactionManager(source))
        val repo = NutriRepository(jdbc)
        val ids = SnowflakeIdGenerator()
        val service = NutriService(repo, ids, mockk(), mockk(), mockk(), mockk())
        val results = NutritionAnalysisResultService(NutritionResultRepository(jdbc), repo, ids, CanonicalEventJson(ObjectMapper()))
        val user = AuthenticatedUser(UUID.randomUUID())
        val session = UUID.randomUUID()
        jdbc.update("""INSERT INTO nutri.meal_capture_sessions(capture_session_id,user_id,client_request_id,status,timezone,expires_at)
            VALUES (?,?,?,'completed','UTC',now())""", session, user.userId, UUID.randomUUID())
        jdbc.update("""INSERT INTO nutri.meal_records(meal_id,capture_session_id,user_id,meal_type,consumed_at,timezone,local_date,analysis_status)
            VALUES (1,?,?,'lunch',now(),'UTC',current_date,'completed')""", session, user.userId)
        jdbc.update("""INSERT INTO nutri.meal_items(item_id,meal_id,sequence_no,display_name,estimated_weight_g)
            VALUES (1,1,1,'test',100)""")

        fun submitRound(round: Int): String {
            jdbc.update("""INSERT INTO nutri.meal_capture_images(image_id,capture_session_id,slot_no,bucket,object_key,
                content_type,content_length,status,confirmed_at,upload_round)
                VALUES (?,?,?,'test',?,'image/jpeg',100,'confirmed',now(),?)""", round, session, round, "image-$round", round)
            MDC.putCloseable("traceId", "same-http-trace").use {
                val queued = tx.execute { service.reanalyzeMeal(user, 1) }
                assertEquals("completed", queued.analysisStatus)
                assertEquals("queued", queued.portionRefinementStatus)
            }
            return jdbc.queryForObject("""SELECT payload->>'trace_id' FROM nutri.integration_outbox
                WHERE aggregate_id=? ORDER BY created_at DESC LIMIT 1""", String::class.java, session)!!
        }

        fun deliver(trace: String, image: Int, leftover: Int) {
            val raw = """{"event_id":"${UUID.randomUUID()}","event_type":"nutrition.portion_refinement.completed.v1",
                "schema_version":"1.0","occurred_at":"2026-12-01T10:00:00Z","producer":"HealthMind",
                "trace_id":"$trace","subject_id":"${user.userId}","aggregate_type":"meal","aggregate_id":"1",
                "payload":{"task_id":"${UUID.randomUUID()}","capture_session_id":"$session","meal_id":1,
                "result_version":1,"overall_confidence":0.8,"no_after_meal_image_detected":false,
                "image_stages":[{"image_id":$image,"stage":"after_meal"}],
                "item_portions":[{"item_id":1,"leftover_weight_grams":$leftover,"estimated_consumed_ratio":0.5,"confidence":0.9}]}}"""
            tx.executeWithoutResult { results.processRefinement(raw) }
        }

        val first = submitRound(2)
        deliver(first, 2, 75)
        val second = submitRound(3)
        assertNotEquals(first, second)
        deliver(first, 2, 0)
        val pending = service.meal(user, 1)
        assertEquals("queued", pending.portionRefinementStatus)
        assertEquals("0.2500", pending.items.single().consumedRatio.toPlainString())
        deliver(second, 3, 50)
        val completed = service.meal(user, 1)
        assertEquals("completed", completed.analysisStatus)
        assertEquals("completed", completed.portionRefinementStatus)
        assertEquals("0.5000", completed.items.single().consumedRatio.toPlainString())
    }
}
