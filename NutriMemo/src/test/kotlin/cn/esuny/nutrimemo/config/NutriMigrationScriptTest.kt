package cn.esuny.nutrimemo.config

import org.junit.jupiter.api.Test
import kotlin.test.assertContains
import kotlin.test.assertFalse

class NutriMigrationScriptTest {
    private val reports = requireNotNull(
        javaClass.classLoader.getResource("db/migration/V3__persist_analysis_reports.sql"),
    ).readText()

    @Test
    fun `initial migration defines photo capture and dynamic nutrition tables`() {
        val sql = requireNotNull(javaClass.classLoader.getResource("db/migration/V1__create_nutri_data_collection.sql")).readText()
        listOf(
            "meal_capture_sessions", "meal_capture_images", "integration_outbox", "integration_inbox",
            "meal_records", "meal_items", "meal_item_nutrient_values", "meal_nutrition_values",
            "daily_nutrition_summaries", "daily_nutrition_values", "pg_trgm",
            "SODIUM", "VITAMIN_C", "analysis_status", "queued"
        ).forEach { assertContains(sql, it) }
        assertFalse(sql.contains("nutri.foods"))
        assertFalse(sql.contains("food_nutrient_values"))
        assertFalse(sql.contains("meal_item_nutrient_snapshots"))
        assertFalse(sql.contains("uq_outbox_capture_event"))
        assertContains(sql, "status IN ('created', 'uploading')")
    }

    @Test
    fun `analysis report migration adds review state ordering fields and dead letter audit`() {
        listOf(
            "needs_review",
            "meal_analysis_reports",
            "source_event_id",
            "event_occurred_at",
            "analysis_result_dead_letters",
            "payload_sha256",
            "failure_code",
        ).forEach { assertContains(reports, it) }
        assertContains(reports, "source_event_id UUID NOT NULL UNIQUE")
        assertContains(reports, "status IN ('completed', 'failed', 'needs_review')")
        assertContains(reports, "reason_code ~ '^[A-Z0-9_]{1,64}\$'")
    }

    @Test
    fun `portion migration adds distinct baseline and consumed values`() {
        val sql = requireNotNull(
            javaClass.classLoader.getResource("db/migration/V4__add_portion_tracking.sql"),
        ).readText()
        assertContains(sql, "CHECK (diners_count BETWEEN 1 AND 50)")
        assertContains(sql, "CHECK (consumed_ratio BETWEEN 0 AND 3.0000)")
        assertContains(sql, "SET consumed_weight_g = estimated_weight_g")
        assertContains(sql, "SET base_amount = amount")
        assertContains(sql, "ALTER COLUMN base_amount SET NOT NULL")
    }

    @Test
    fun `V5 keeps image stages nullable and refinement independent of primary status`() {
        val sql = requireNotNull(javaClass.classLoader.getResource(
            "db/migration/V5__add_supplemental_images_and_portion_refinement.sql",
        )).readText()
        listOf("upload_round SMALLINT NOT NULL DEFAULT 1", "CHECK (upload_round >= 1)",
            "ai_detected_stage VARCHAR(16)", "'before_meal', 'after_meal', 'unclear'",
            "portion_refinement_status VARCHAR(16) NOT NULL DEFAULT 'idle'", "portion_refinement_message VARCHAR(500)",
        ).forEach { assertContains(sql, it) }
        assertFalse(sql.contains("SET analysis_status"))
    }
}
