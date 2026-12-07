package cn.esuny.healthmind.application.service

import cn.esuny.contracts.integration.v1.NutritionEventTypes
import cn.esuny.healthmind.application.port.out.AgentRunPort
import cn.esuny.healthmind.application.port.out.AgentRunState
import cn.esuny.healthmind.application.port.out.TaskOutboxMessage
import cn.esuny.healthmind.domain.task.AgentRunResult
import cn.esuny.healthmind.domain.task.AgentSubmissionState
import cn.esuny.healthmind.domain.task.FailureCategory
import cn.esuny.healthmind.domain.task.TaskExecution
import cn.esuny.healthmind.domain.task.TaskExecutionException
import cn.esuny.healthmind.infrastructure.config.HealthMindProperties
import cn.esuny.healthmind.infrastructure.database.TaskCommandRepository
import cn.esuny.healthmind.infrastructure.json.CanonicalJson
import cn.esuny.healthmind.infrastructure.json.JsonSchemaService
import io.micrometer.core.instrument.simple.SimpleMeterRegistry
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import io.mockk.verify
import org.junit.jupiter.api.Test
import tools.jackson.databind.ObjectMapper
import java.util.UUID
import kotlin.test.assertEquals

class TaskExecutionServiceTest {
    private val repository = mockk<TaskCommandRepository>(relaxed = true)
    private val agent = mockk<AgentRunPort>()
    private val canonical = CanonicalJson(ObjectMapper())
    private val mealTaskAdapter = MealTaskAdapter(ObjectMapper(), canonical, HealthMindProperties())
    private val service = TaskExecutionService(repository, agent, mealTaskAdapter, JsonSchemaService(canonical), canonical, SimpleMeterRegistry())

    @Test
    fun `submits an unsubmitted attempt and stores the returned run id`() {
        val command = command()
        val runId = UUID.randomUUID()
        every { repository.claimDue() } returns command
        every { agent.start(command) } returns runId

        service.advanceNext()

        verify(exactly = 1) { agent.start(command) }
        verify(exactly = 1) { repository.attachRun(command, runId) }
        verify(exactly = 0) { repository.fail(any(), any(), any(), any(), any()) }
    }

    @Test
    fun `uncertain submission is reconciled without posting another run`() {
        val command = command()
        every { repository.claimDue() } returns command
        every { agent.start(command) } throws TaskExecutionException("AGENT_UNAVAILABLE", FailureCategory.TRANSIENT, "offline")

        service.advanceNext()

        verify(exactly = 0) { repository.fail(any(), any(), any(), any(), any()) }
        verify(exactly = 0) { repository.attachRun(any(), any()) }
        verify(exactly = 1) { repository.markSubmissionUnknown(command) }

        val uncertain = command.copy(agentSubmissionState = AgentSubmissionState.UNCERTAIN)
        every { repository.claimDue() } returns uncertain
        every { agent.reconcile(uncertain) } returns null
        service.advanceNext()

        verify(exactly = 1) { agent.start(command) }
        verify(exactly = 1) { agent.reconcile(uncertain) }
        verify(exactly = 1) { repository.schedulePoll(uncertain) }
    }

    @Test
    fun `failure before run submission can retry after the service recovers`() {
        val command = command()
        every { repository.claimDue() } returns command
        every { agent.start(command) } throws TaskExecutionException(
            "AGENT_UNAVAILABLE", FailureCategory.TRANSIENT, "thread unavailable",
            safeToRetrySubmission = true,
        )

        service.advanceNext()

        verify(exactly = 1) { repository.resetSubmission(command) }
        verify(exactly = 0) { repository.markSubmissionUnknown(command) }
    }

    @Test
    fun `active run is rescheduled without writing a result`() {
        val command = command().copy(agentRunId = UUID.randomUUID())
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Active

        service.advanceNext()

        verify(exactly = 1) { repository.schedulePoll(command) }
        verify(exactly = 0) { repository.complete(any(), any(), any(), any()) }
    }

    @Test
    fun `successful run persists result after validating the schema`() {
        val runId = UUID.randomUUID()
        val command = command().copy(agentRunId = runId)
        val result = AgentRunResult(runId, """{"overall_confidence":0.9,"items":[]}""")
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(result)

        service.advanceNext()

        val outbox = slot<TaskOutboxMessage>()
        verify(exactly = 1) { repository.complete(command, result, any(), capture(outbox)) }
        assertEquals(NutritionEventTypes.ANALYSIS_COMPLETED, outbox.captured.eventType)
        verify(exactly = 0) { repository.fail(any(), any(), any(), any(), any()) }
    }

    @Test
    fun `failed agent run emits a technical failure event`() {
        val command = command().copy(agentRunId = UUID.randomUUID())
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Failed(
            code = "AGENT_RUN_FAILED",
            category = FailureCategory.PERMANENT,
            summary = "model failed",
        )

        service.advanceNext()

        val outbox = slot<TaskOutboxMessage>()
        verify(exactly = 1) {
            repository.fail(command, any(), FailureCategory.PERMANENT, "AGENT_RUN_FAILED", capture(outbox))
        }
        assertEquals(NutritionEventTypes.ANALYSIS_FAILED, outbox.captured.eventType)
        verify(exactly = 0) { repository.complete(any(), any(), any(), any()) }
    }

    @Test
    fun `late result from another run cannot complete the current attempt`() {
        val command = command().copy(agentRunId = UUID.randomUUID())
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(
            AgentRunResult(UUID.randomUUID(), """{"overall_confidence":0.9,"items":[]}"""),
        )

        service.advanceNext()

        verify(exactly = 1) { repository.fail(command, any(), FailureCategory.CONTRACT, "AGENT_RUN_MISMATCH", any()) }
        verify(exactly = 0) { repository.complete(any(), any(), any(), any()) }
    }

    @Test
    fun `missing before image produces a permanent non retryable failed event`() {
        val runId = UUID.randomUUID()
        val command = command().copy(agentRunId = runId)
        val code = "MISSING_BEFORE_MEAL_IMAGE"
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(AgentRunResult(runId,
            """{"status":"needs_review","reason_code":"$code","message":"missing before image"}"""))
        service.advanceNext()
        val event = slot<cn.esuny.healthmind.application.port.out.TaskOutboxMessage>()
        verify { repository.fail(command, any(), FailureCategory.PERMANENT, code, capture(event)) }
        assertEquals("nutrition.analysis.failed.v1", event.captured.eventType)
        val payload = event.captured.payload.path("payload")
        assertEquals(code, payload.path("error_code").asString())
        assertEquals("permanent", payload.path("failure_category").asString())
        assertEquals(false, payload.path("retryable").booleanValue())
    }

    @Test
    fun `review output emits a failure instead of a nutrition result`() {
        val runId = UUID.randomUUID()
        val command = command().copy(agentRunId = runId)
        val result = AgentRunResult(runId, """{"status":"needs_review","reason_code":"IMAGE_UNAVAILABLE","message":"no image"}""")
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(result)

        service.advanceNext()

        val outbox = slot<cn.esuny.healthmind.application.port.out.TaskOutboxMessage>()
        verify(exactly = 1) {
            repository.fail(command, any(), FailureCategory.PERMANENT, "AGENT_NEEDS_REVIEW", capture(outbox))
        }
        assertEquals("nutrition.analysis.review_required.v1", outbox.captured.eventType)
        assertEquals("IMAGE_UNAVAILABLE", outbox.captured.payload.path("payload").path("reason_code").asString())
        assertEquals(false, outbox.captured.payload.path("payload").path("retryable").booleanValue())
        verify(exactly = 0) { repository.complete(any(), any(), any(), any()) }
    }

    @Test
    fun `invalid review reason code is normalized before publishing`() {
        val runId = UUID.randomUUID()
        val command = command().copy(agentRunId = runId)
        val result = AgentRunResult(
            runId,
            """{"status":"needs_review","reason_code":"not a wire code","message":"needs a human"}""",
        )
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(result)

        service.advanceNext()

        val outbox = slot<TaskOutboxMessage>()
        verify(exactly = 1) {
            repository.fail(command, any(), FailureCategory.PERMANENT, "AGENT_NEEDS_REVIEW", capture(outbox))
        }
        assertEquals("REVIEW_REQUIRED", outbox.captured.payload.path("payload").path("reason_code").asString())
    }

    @Test
    fun `malformed agent output never becomes a successful nutrition result`() {
        val runId = UUID.randomUUID()
        val command = command().copy(agentRunId = runId)
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(AgentRunResult(runId, "not-json"))

        service.advanceNext()

        verify(exactly = 1) { repository.fail(command, any(), FailureCategory.CONTRACT, "AGENT_OUTPUT_INVALID", any()) }
        verify(exactly = 0) { repository.complete(any(), any(), any(), any()) }
    }

    @Test
    fun `refinement result and no-after success use a separate topic without baseline data`() {
        val session = UUID.randomUUID()
        for (result in listOf(noAfter,
            """{"overall_confidence":0.9,"no_after_meal_image_detected":false,"item_portions":[{"item_id":9,"leftover_weight_grams":20,"estimated_consumed_ratio":0.8,"confidence":0.9}],"image_stages":[{"image_id":2,"stage":"after_meal"}]}""",
        )) {
            val command = refinement(session)
            every { repository.claimDue() } returns command
            val run = AgentRunResult(command.agentRunId!!, result)
            every { agent.inspect(command) } returns AgentRunState.Succeeded(run)
            service.advanceNext()
            val event = slot<TaskOutboxMessage>()
            verify { repository.complete(command, run, any(), capture(event)) }
            assertEquals(NutritionEventTypes.PORTION_REFINEMENT_COMPLETED, event.captured.eventType)
            assertEquals("nutrition-portion-refinement-completed", event.captured.destinationKey)
            assertEquals(session.toString(), event.captured.partitionKey)
            assertEquals(false, event.captured.payload.path("payload").has("items"))
        }
    }

    @Test
    fun `refinement rejects baseline malformed duplicate contradictory and pinned-schema-invalid outputs`() {
        val duplicateStage = noAfter.replace("""{"image_id":2,"stage":"before_meal"}""",
            """{"image_id":2,"stage":"before_meal"},{"image_id":2,"stage":"unclear"}""")
        val cases = listOf(
            Triple("{}", """{"overall_confidence":1,"items":[]}""", "OUTPUT_CONTRACT_INVALID"),
            Triple("{}", "not-json", "AGENT_OUTPUT_INVALID"),
            Triple("{}", duplicateStage, "OUTPUT_CONTRACT_INVALID"),
            Triple("{}", noAfter.replace("before_meal", "after_meal"), "OUTPUT_CONTRACT_INVALID"),
            Triple("""{"required":["items"]}""", noAfter, "OUTPUT_CONTRACT_INVALID"),
        )
        for ((schema, output, code) in cases) {
            val command = refinement().copy(outputSchema = schema)
            every { repository.claimDue() } returns command
            every { agent.inspect(command) } returns AgentRunState.Succeeded(AgentRunResult(command.agentRunId!!, output))
            service.advanceNext()
            val event = slot<TaskOutboxMessage>()
            verify { repository.fail(command, any(), FailureCategory.CONTRACT, code, capture(event)) }
            assertEquals("portion_refinement", event.captured.payload.path("payload").path("analysis_mode").asString())
            verify(exactly = 0) { repository.complete(command, any(), any(), any()) }
        }
        val full = command().copy(agentRunId = UUID.randomUUID())
        every { repository.claimDue() } returns full
        every { agent.inspect(full) } returns AgentRunState.Succeeded(AgentRunResult(full.agentRunId!!, noAfter))
        service.advanceNext()
        verify { repository.fail(full, any(), FailureCategory.CONTRACT, "OUTPUT_CONTRACT_INVALID", any()) }
    }

    @Test
    fun `refinement review cannot change the primary meal review state`() {
        val command = refinement()
        every { repository.claimDue() } returns command
        every { agent.inspect(command) } returns AgentRunState.Succeeded(AgentRunResult(command.agentRunId!!,
            """{"status":"needs_review","reason_code":"IMAGE_UNAVAILABLE","message":"Unreadable"}"""))
        service.advanceNext()
        val event = slot<TaskOutboxMessage>()
        verify { repository.fail(command, any(), FailureCategory.PERMANENT, "IMAGE_UNAVAILABLE", capture(event)) }
        assertEquals(NutritionEventTypes.ANALYSIS_FAILED, event.captured.eventType)
        assertEquals("portion_refinement", event.captured.payload.path("payload").path("analysis_mode").asString())
    }

    private val noAfter = """{"overall_confidence":0.8,"no_after_meal_image_detected":true,"item_portions":[],"image_stages":[{"image_id":2,"stage":"before_meal"}]}"""

    private fun refinement(session: UUID = UUID.randomUUID()) = command().copy(agentRunId = UUID.randomUUID(),
        contextManifest = """{"capture_session_id":"$session","meal_id":42,"analysis_mode":"portion_refinement"}""")

    private fun command() = TaskExecution(
        taskId = UUID.randomUUID(), attemptId = UUID.randomUUID(), attemptNo = 1, maxAttempts = 3,
        lockVersion = 1, taskTypeCode = MealTaskAdapter.MEAL_ANALYSIS_TASK_TYPE, subjectId = UUID.randomUUID(),
        aggregateType = "meal", aggregateId = "42",
        contextManifest = "{\"capture_session_id\":\"${UUID.randomUUID()}\",\"meal_id\":42}", traceId = "trace-1",
        releaseId = UUID.randomUUID(), agentDeploymentKey = "meal-v1", agentAssistantId = "meal-analysis",
        agentArtifactSha256 = "a".repeat(64), outputSchemaVersion = "1.0", outputSchema = "{}", timeoutSeconds = 120,
    )
}
