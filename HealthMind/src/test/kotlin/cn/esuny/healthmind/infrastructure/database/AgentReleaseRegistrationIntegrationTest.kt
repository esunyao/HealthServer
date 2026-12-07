package cn.esuny.healthmind.infrastructure.database

import cn.esuny.healthmind.infrastructure.config.FlywayConfig
import cn.esuny.healthmind.infrastructure.json.CanonicalJson
import org.flywaydb.core.Flyway
import org.flywaydb.core.api.FlywayException
import org.junit.jupiter.api.AfterAll
import org.junit.jupiter.api.BeforeAll
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestInstance
import org.springframework.jdbc.core.JdbcTemplate
import tools.jackson.databind.ObjectMapper
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue
import java.util.UUID

@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AgentReleaseRegistrationIntegrationTest {
    private lateinit var jdbc: JdbcTemplate

    @BeforeAll
    fun startPostgres() = TestPostgres.start()

    @AfterAll
    fun stopPostgres() = TestPostgres.stop()

    private fun migrateFreshSchema(target: String? = null) {
        val dataSource = TestPostgres.dataSource()
        dataSource.connection.use { connection ->
            connection.createStatement().use { it.execute("DROP SCHEMA IF EXISTS healthmind CASCADE") }
        }
        val flyway = FlywayConfig().flyway(dataSource)
        val initial = if (target == null) flyway else Flyway.configure().configuration(flyway.configuration).target(target).load()
        assertTrue(initial.migrate().success)
        jdbc = JdbcTemplate(dataSource)
    }

    private fun registration(releaseId: UUID, actorId: UUID) = linkedMapOf(
        "release_id" to releaseId.toString(),
        "release_version" to "registration-test-v1",
        "deployment_key" to "registration-test-deployment",
        "assistant_id" to "registration-test-assistant",
        "artifact_sha256" to "a".repeat(64),
        "input_schema_version" to "1.0",
        "input_schema" to """{"type":"object","additionalProperties":false}""",
        "input_schema_sha256" to "b".repeat(64),
        "output_schema_version" to "1.0",
        "output_schema" to """{"type":"object","additionalProperties":false}""",
        "output_schema_sha256" to "c".repeat(64),
        "timeout_seconds" to "120",
        "max_attempts" to "3",
        "actor_id" to actorId.toString(),
        "reason" to "PostgreSQL registration regression",
        "trace_id" to "registration-regression",
    )

    @Test
    fun `psql registration snapshots tool schemas and promoted release remains valid`() {
        migrateFreshSchema()
        val releaseId = UUID.randomUUID()
        val actorId = UUID.randomUUID()
        val variables = registration(releaseId, actorId)
        jdbc.update(
            "UPDATE healthmind.ai_tool_definitions SET active=FALSE WHERE tool_code='orion.nutrition_context.get'",
        )
        assertFailsWith<IllegalStateException> {
            TestPostgres.executePsql("/db/manual/register_agent_release.sql", variables)
        }
        assertEquals(0, jdbc.queryForObject(
            "SELECT COUNT(*) FROM healthmind.workflow_releases WHERE release_id=?", Int::class.java, releaseId,
        ))
        assertEquals(0, jdbc.queryForObject(
            "SELECT COUNT(*) FROM healthmind.workflow_release_tools WHERE release_id=?", Int::class.java, releaseId,
        ))
        assertEquals(0, jdbc.queryForObject(
            "SELECT COUNT(*) FROM healthmind.workflow_release_audits WHERE release_id=?", Int::class.java, releaseId,
        ))

        jdbc.update(
            "UPDATE healthmind.ai_tool_definitions SET active=TRUE WHERE tool_code='orion.nutrition_context.get'",
        )
        TestPostgres.executePsql("/db/manual/register_agent_release.sql", variables)

        assertEquals("candidate", jdbc.queryForObject(
            "SELECT status FROM healthmind.workflow_releases WHERE release_id=?", String::class.java, releaseId,
        ))
        assertEquals(2, jdbc.queryForObject(
            "SELECT COUNT(*) FROM healthmind.workflow_release_tools WHERE release_id=?", Int::class.java, releaseId,
        ))
        assertEquals(0, jdbc.queryForObject(
            """SELECT COUNT(*)
                 FROM healthmind.workflow_release_tools rt
                 JOIN healthmind.ai_tool_definitions d USING (tool_id)
                WHERE rt.release_id=? AND (
                    rt.request_schema_version IS DISTINCT FROM d.request_schema_version OR
                    rt.request_schema IS DISTINCT FROM d.request_schema OR
                    rt.request_schema_sha256 IS DISTINCT FROM d.request_schema_sha256 OR
                    rt.response_schema_version IS DISTINCT FROM d.response_schema_version OR
                    rt.response_schema IS DISTINCT FROM d.response_schema OR
                    rt.response_schema_sha256 IS DISTINCT FROM d.response_schema_sha256
                )""",
            Int::class.java,
            releaseId,
        ))

        TestPostgres.executePsql(
            "/db/manual/promote_workflow_release.sql",
            mapOf(
                "release_id" to releaseId.toString(),
                "actor_id" to actorId.toString(),
                "reason" to "PostgreSQL registration regression promotion",
                "trace_id" to "registration-regression-promotion",
            ),
        )
        assertEquals("production", jdbc.queryForObject(
            "SELECT status FROM healthmind.workflow_releases WHERE release_id=?", String::class.java, releaseId,
        ))
    }

    private fun applyV8() = Flyway.configure()
        .configuration(FlywayConfig().flyway(requireNotNull(jdbc.dataSource)).configuration)
        .target("8").load().migrate()

    @Test
    fun `V8 changes only the active response and preserves a promoted V7 release and both bindings`() {
        migrateFreshSchema("7")
        val variables = registration(UUID.randomUUID(), UUID.randomUUID())
        TestPostgres.executePsql("/db/manual/register_agent_release.sql", variables)
        TestPostgres.executePsql("/db/manual/promote_workflow_release.sql", variables)
        val capture = "FROM healthmind.ai_tool_definitions WHERE tool_code='nutrimemo.capture_context.get'"
        fun snapshots() = listOf(
            jdbc.queryForList("SELECT * FROM healthmind.workflow_releases ORDER BY release_id"),
            jdbc.queryForList("SELECT * FROM healthmind.workflow_release_tools ORDER BY release_id, tool_id"),
            jdbc.queryForList("SELECT * FROM healthmind.ai_tool_definitions WHERE tool_code='orion.nutrition_context.get'"),
        )
        val before = snapshots()
        assertEquals(listOf(1, 2, 1), before.map { it.size })
        assertEquals("production", before[0].single()["status"])
        val definition = jdbc.queryForMap("SELECT * $capture")
        val binding = before[1].single { it["tool_id"] == definition["tool_id"] }
        assertEquals("1.1", binding["response_schema_version"])
        assertEquals(definition["response_schema_sha256"], binding["response_schema_sha256"])
        assertEquals(definition["response_schema"], binding["response_schema"])

        assertEquals(1, applyV8().migrationsExecuted)
        assertEquals(before, snapshots())
        val row = jdbc.queryForMap("SELECT * $capture")
        val mutableFields = setOf("response_schema_version", "response_schema", "response_schema_sha256", "updated_at")
        assertEquals(definition - mutableFields, row - mutableFields)
        assertEquals("1.2", row["response_schema_version"])
        val canonical = CanonicalJson(ObjectMapper())
        assertEquals(canonical.sha256(canonical.parse(row.getValue("response_schema").toString())), row["response_schema_sha256"])
    }

    @Test
    fun `V8 aborts when the capture definition is missing`() {
        migrateFreshSchema("7")
        val rename = "UPDATE healthmind.ai_tool_definitions SET tool_code=? WHERE tool_code=?"
        val code = "nutrimemo.capture_context.get"
        assertEquals(1, jdbc.update(rename, "test.missing", code))
        try {
            val error = assertFailsWith<FlywayException> { applyV8() }
            assertTrue(generateSequence<Throwable>(error) { it.cause }.any {
                it.message.orEmpty().contains("V8 expected exactly one nutrimemo.capture_context.get definition, updated 0")
            })
        } finally {
            assertEquals(1, jdbc.update(rename, code, "test.missing"))
        }
        assertEquals(1, applyV8().migrationsExecuted)
    }
}
