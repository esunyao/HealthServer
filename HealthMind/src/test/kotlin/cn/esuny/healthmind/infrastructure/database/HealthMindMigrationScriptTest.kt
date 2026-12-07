package cn.esuny.healthmind.infrastructure.database

import cn.esuny.healthmind.infrastructure.config.FlywayConfig
import cn.esuny.healthmind.domain.task.TaskExecutionException
import cn.esuny.healthmind.infrastructure.json.CanonicalJson
import cn.esuny.healthmind.infrastructure.json.JsonSchemaService
import org.springframework.jdbc.datasource.DriverManagerDataSource
import tools.jackson.databind.ObjectMapper
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class HealthMindMigrationScriptTest {
    private val migration = requireNotNull(javaClass.getResource("/db/migration/V1__create_healthmind_schema.sql")).readText()
    private val seeds = requireNotNull(javaClass.getResource("/db/migration/V2__seed_stable_definitions.sql")).readText()
    private val cutover = requireNotNull(javaClass.getResource("/db/migration/V4__replace_dify_with_agent_runs.sql")).readText()
    private val submission = requireNotNull(javaClass.getResource("/db/migration/V5__track_agent_submission_state.sql")).readText()
    private val hardening = requireNotNull(javaClass.getResource("/db/migration/V6__harden_task_run_integrity.sql")).readText()
    private val notes = requireNotNull(javaClass.getResource("/db/migration/V7__add_meal_notes_to_capture_context.sql")).readText()

    @Test
    fun `migration declares workbook twelve tables`() {
        val tables = Regex("(?m)^CREATE TABLE ([a-z_]+) ").findAll(migration).map { it.groupValues[1] }.toSet()
        assertEquals(
            setOf(
                "ai_task_types", "workflow_releases", "workflow_release_audits", "ai_tool_definitions",
                "workflow_release_tools", "ai_tasks", "ai_task_attempts", "ai_task_results",
                "ai_task_artifacts", "ai_tool_invocations", "integration_inbox", "integration_outbox",
            ),
            tables,
        )
    }

    @Test
    fun `migration includes concurrency and lifecycle constraints`() {
        assertTrue(migration.contains("uk_workflow_releases_production"))
        assertTrue(migration.contains("uk_ai_tasks_idempotency"))
        assertTrue(migration.contains("ck_ai_tasks_lifecycle"))
        assertTrue(migration.contains("idx_integration_outbox_delivery"))
    }

    @Test
    fun `stable tools seed explicit request and response contracts`() {
        assertTrue(seeds.contains("\"required\":[\"attempt_id\",\"task_id\"]"))
        assertTrue(seeds.contains("\"required\":[\"capture_session_id\",\"meal_id\",\"meal_type\""))
        assertTrue(seeds.contains("\"required\":[\"subject_id\",\"age_years\",\"gender\""))
        assertTrue(seeds.contains("'{}'::jsonb").not())
    }

    @Test
    fun `agent cutover keeps stable definitions and replaces provider fields`() {
        assertTrue(cutover.contains("TRUNCATE TABLE"))
        assertFalse(cutover.contains("healthmind.ai_task_types,"))
        assertFalse(cutover.contains("healthmind.ai_tool_definitions,"))
        assertTrue(cutover.contains("ADD COLUMN agent_deployment_key"))
        assertTrue(cutover.contains("ADD COLUMN agent_run_id UUID"))
        assertTrue(cutover.contains("ADD COLUMN agent_managed BOOLEAN NOT NULL DEFAULT FALSE"))
        assertTrue(cutover.contains("DROP COLUMN dify_workflow_run_id"))
        assertTrue(cutover.contains("trg_protect_agent_release_identity"))
        assertTrue(cutover.contains("trg_protect_promoted_agent_tools"))
    }

    @Test
    fun `submission state migration preserves the existing cutover history`() {
        assertTrue(submission.contains("ADD COLUMN agent_submission_state"))
        assertTrue(submission.contains("'new', 'submitting', 'uncertain', 'attached'"))
    }

    @Test
    fun `V6 adds fenced provenance without clearing existing rows`() {
        assertFalse(hardening.contains("TRUNCATE TABLE", ignoreCase = true))
        assertTrue(hardening.contains("multiple active attempts"))
        assertTrue(hardening.contains("lease_version BIGINT NOT NULL DEFAULT 0"))
        assertTrue(hardening.contains("uk_ai_task_attempts_active_task"))
        assertTrue(hardening.contains("fk_ai_task_results_attempt_provenance"))
        assertTrue(hardening.contains("request_schema_sha256"))
        assertTrue(hardening.contains("claim_version BIGINT NOT NULL DEFAULT 0"))
    }

    @Test
    fun `V7 adds notes only to the capture context definition`() {
        assertTrue(notes.contains("tool_code = 'nutrimemo.capture_context.get'"))
        assertTrue(notes.contains("\"notes\":{\"type\":[\"string\",\"null\"],\"maxLength\":1000}"))
        assertTrue(notes.contains("\"required\":[\"capture_session_id\",\"meal_id\",\"meal_type\",\"consumed_at\",\"timezone\",\"image_urls\"]"))
        assertTrue(notes.contains("response_schema_version = '1.1'"))
        assertTrue(notes.contains("updated_rows <> 1"))
        assertFalse(notes.contains("workflow_release_tools"))
        assertFalse(notes.contains("orion.nutrition_context.get"))
    }

    @Test
    fun `V8 pins the canonical digest and validates the two capture response shapes offline`() {
        val sql = requireNotNull(javaClass.getResource("/db/migration/V8__add_refinement_context_to_capture_context.sql")).readText()
        val schema = sql.substringAfter("\$tool\$").substringBefore("\$tool\$")
        val mapper = ObjectMapper()
        val canonical = CanonicalJson(mapper)
        assertTrue(sql.contains("response_schema_sha256 = '${canonical.sha256(canonical.parse(schema))}'"))
        assertTrue(sql.contains("WHERE tool_code = 'nutrimemo.capture_context.get'"))
        assertTrue(sql.contains("response_schema_version = '1.2'"))
        assertTrue(sql.contains("GET DIAGNOSTICS updated_rows = ROW_COUNT"))
        assertTrue(sql.contains("updated_rows <> 1"))
        assertFalse(sql.contains("workflow_release"))
        assertFalse(sql.contains("orion.nutrition_context.get"))

        val validator = JsonSchemaService(canonical)
        val image = mapOf("content_type" to "image/jpeg", "content_length" to 10, "url" to "https://example.invalid/image",
            "expires_in_seconds" to 60, "image_id" to 4, "upload_round" to 1, "ai_detected_stage" to null)
        val item = mapOf("item_id" to 7, "display_name" to "Rice", "serving_weight_g" to 62.5)
        val full = mapOf("capture_session_id" to "00000000-0000-0000-0000-000000000001", "meal_id" to 1,
            "meal_type" to "lunch", "consumed_at" to "2026-01-01T12:00:00Z", "timezone" to "UTC",
            "image_urls" to listOf(image), "analysis_mode" to "full_analysis", "existing_items" to emptyList<Any>())
        val refined = full + mapOf("analysis_mode" to "portion_refinement", "existing_items" to listOf(item))
        fun validate(value: Map<String, Any>) = validator.validate(schema, canonical.parse(mapper.writeValueAsString(value)))
        validate(full)
        for (stage in listOf("before_meal", "after_meal", "unclear")) {
            validate(refined + ("image_urls" to listOf(image + mapOf("upload_round" to 2, "ai_detected_stage" to stage))))
        }
        val invalidImages = listOf(image - "image_id", image - "ai_detected_stage", image + ("upload_round" to 0),
            image + ("ai_detected_stage" to "unknown"), image + ("image_id" to "4"))
        val invalidItems = listOf(item - "item_id", item + ("serving_weight_g" to 0), item + ("base_amount" to 1))
        val invalid = listOf(full - "analysis_mode", full - "existing_items", full + ("analysis_mode" to "unknown"),
            full + ("existing_items" to listOf(item)), refined + ("existing_items" to emptyList<Any>()),
            full + ("image_urls" to List(11) { image }))
        (invalid + invalidImages.map { full + ("image_urls" to listOf(it)) }
            + invalidItems.map { refined + ("existing_items" to listOf(it)) }).forEach {
            assertFailsWith<TaskExecutionException> { validate(it) }
        }
    }

    @Test
    fun `flyway does not interpret json schema as placeholders`() {
        val dataSource = DriverManagerDataSource("jdbc:postgresql://localhost:1/unused", "unused", "unused")

        val flyway = FlywayConfig().flyway(dataSource)

        assertFalse(flyway.configuration.isPlaceholderReplacement)
    }
}
