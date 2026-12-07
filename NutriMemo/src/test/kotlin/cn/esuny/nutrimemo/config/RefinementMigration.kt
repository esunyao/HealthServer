package cn.esuny.nutrimemo.config

import cn.esuny.nutrimemo.identity.AuthenticatedUser
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.NutriService
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import io.mockk.mockk
import org.flywaydb.core.Flyway
import org.springframework.dao.DataIntegrityViolationException
import org.springframework.jdbc.core.JdbcTemplate
import java.util.UUID
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

internal fun verifyRefinementMigration(jdbc: JdbcTemplate) {
    jdbc.update("UPDATE nutri.meal_records SET analysis_status='completed' WHERE meal_id=1")
    jdbc.update(
        """
        INSERT INTO nutri.meal_capture_images(image_id,capture_session_id,slot_no,bucket,object_key,content_type,content_length)
        SELECT 1,capture_session_id,1,'test','initial','image/jpeg',100 FROM nutri.meal_records WHERE meal_id=1
        """.trimIndent(),
    )
    val user = AuthenticatedUser(UUID.fromString("00000000-0000-0000-0000-000000000002"))
    val service = NutriService(NutriRepository(jdbc), SnowflakeIdGenerator(), mockk(), mockk(), mockk(), mockk())
    val v5 = Flyway.configure().dataSource(requireNotNull(jdbc.dataSource)).schemas("nutri").target("5").load()
    assertEquals("completed", jdbc.queryForObject("SELECT analysis_status FROM nutri.meal_records WHERE meal_id=1", String::class.java))
    assertEquals(1, v5.migrate().migrationsExecuted)
    assertEquals(0, FlywayConfig().flyway(requireNotNull(jdbc.dataSource)).migrate().migrationsExecuted)
    val original = service.meal(user, 1)
    assertEquals("completed", original.analysisStatus)
    fun checkRow(sql: String) = assertEquals(true, jdbc.queryForObject(sql, Boolean::class.javaObjectType))
    checkRow("SELECT upload_round=1 AND ai_detected_stage IS NULL FROM nutri.meal_capture_images WHERE image_id=1")
    checkRow("SELECT portion_refinement_status='idle' AND portion_refinement_message IS NULL FROM nutri.meal_records WHERE meal_id=1")
    val statusUpdate = "UPDATE nutri.meal_records SET portion_refinement_status=?, portion_refinement_message=? WHERE meal_id=1"
    for (status in listOf("queued", "analysing", "completed", "failed", "idle")) {
        assertEquals(1, jdbc.update(statusUpdate, status, "x".repeat(500)))
        val meal = service.meal(user, 1)
        assertEquals(original.analysisStatus, meal.analysisStatus)
        assertEquals(original.items, meal.items)
        assertEquals(original.nutrients, meal.nutrients)
    }
    val imageUpdate = "UPDATE nutri.meal_capture_images SET upload_round=2, ai_detected_stage=? WHERE image_id=1"
    for (stage in listOf("before_meal", "after_meal", "unclear", null)) {
        assertEquals(1, jdbc.update(imageUpdate, stage))
    }
    assertFailsWith<DataIntegrityViolationException> { jdbc.update(statusUpdate, "unknown", null) }
    assertFailsWith<DataIntegrityViolationException> { jdbc.update(statusUpdate, null, null) }
    assertFailsWith<DataIntegrityViolationException> { jdbc.update(statusUpdate, "failed", "x".repeat(501)) }
    assertFailsWith<DataIntegrityViolationException> { jdbc.update(imageUpdate, "unknown") }
    listOf("upload_round=0", "upload_round=NULL", "slot_no=11").forEach { assignment ->
        assertFailsWith<DataIntegrityViolationException> {
            jdbc.update("UPDATE nutri.meal_capture_images SET $assignment WHERE image_id=1")
        }
    }
}
