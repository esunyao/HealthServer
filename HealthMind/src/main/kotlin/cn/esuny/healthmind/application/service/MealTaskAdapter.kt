package cn.esuny.healthmind.application.service

import cn.esuny.contracts.integration.v1.AnalysisModes
import cn.esuny.contracts.integration.v1.NutritionCaptureReadyPayload
import cn.esuny.contracts.integration.v1.NutritionEventTypes
import cn.esuny.contracts.integration.v1.NutritionAnalysisReviewRequiredPayload
import cn.esuny.healthmind.application.port.out.TaskOutcomePort
import cn.esuny.healthmind.application.port.out.RequiredToolSnapshot
import cn.esuny.healthmind.application.port.out.TaskOutboxMessage
import cn.esuny.healthmind.domain.task.TaskExecution
import cn.esuny.healthmind.domain.task.FailureCategory
import cn.esuny.healthmind.domain.task.TaskExecutionException
import cn.esuny.healthmind.infrastructure.config.HealthMindProperties
import cn.esuny.healthmind.infrastructure.json.CanonicalJson
import cn.esuny.healthmind.infrastructure.json.JsonSchemaService
import org.springframework.stereotype.Component
import tools.jackson.databind.JsonNode
import tools.jackson.databind.ObjectMapper
import tools.jackson.databind.node.ObjectNode
import java.util.UUID

@Component
class MealTaskAdapter(
    private val objectMapper: ObjectMapper,
    private val canonicalJson: CanonicalJson,
    private val properties: HealthMindProperties,
    private val schemas: JsonSchemaService = JsonSchemaService(canonicalJson),
) : TaskOutcomePort {
    private val fullSchema = eventSchema("nutrition-analysis-completed-v1")
    private val refinementSchema = eventSchema("nutrition-portion-refinement-completed-v1")

    fun submission(payload: NutritionCaptureReadyPayload): TaskSubmission {
        val mode = AnalysisModes.effective(payload.analysisMode)
        val manifest = objectMapper.createObjectNode()
            .put("capture_session_id", payload.captureSessionId.toString())
            .put("meal_id", payload.mealId)
            .put("analysis_mode", mode)
        return TaskSubmission(MEAL_ANALYSIS_TASK_TYPE, canonicalJson.stringify(manifest),
            REFINEMENT_TOOL.takeIf { mode == AnalysisModes.REFINEMENT })
    }

    fun context(contextManifest: String): MealContext {
        val manifest = canonicalJson.parse(contextManifest)
        val captureSessionId = runCatching {
            UUID.fromString(manifest.path("capture_session_id").asString())
        }.getOrElse { throw IllegalArgumentException("Meal task context has an invalid capture_session_id", it) }
        val mealId = manifest.path("meal_id").asLong()
        require(mealId > 0) { "Meal task context has an invalid meal_id" }
        return MealContext(captureSessionId, mealId, AnalysisModes.effective(manifest.get("analysis_mode")?.asString()))
    }

    override fun completedEvent(command: TaskExecution, result: JsonNode): TaskOutboxMessage {
        require(command.taskTypeCode == MEAL_ANALYSIS_TASK_TYPE) { "Meal adapter cannot handle ${command.taskTypeCode}" }
        val meal = context(command.contextManifest)
        val refinement = meal.analysisMode == AnalysisModes.REFINEMENT
        val type = if (refinement) NutritionEventTypes.PORTION_REFINEMENT_COMPLETED else NutritionEventTypes.ANALYSIS_COMPLETED
        val eventId = UUID.randomUUID()
        val payload = (result.deepCopy() as? ObjectNode)
            ?: invalidOutput("Meal analysis result must be an object")
        if (listOf("task_id", "capture_session_id", "meal_id", "result_version").any { payload.has(it) }) {
            invalidOutput("Agent result contains server-owned fields")
        }
        payload.put("task_id", command.taskId.toString())
            .put("capture_session_id", meal.captureSessionId.toString())
            .put("meal_id", meal.mealId)
            .put("result_version", 1)
        val envelope = integrationEnvelope(command, eventId, type, payload)
        schemas.validate(if (refinement) refinementSchema else fullSchema, envelope)
        for ((array, id) in listOf("image_stages" to "image_id", "item_portions" to "item_id")) {
            val ids = payload.path(array).asSequence().map { it.path(id).longValue() }.toList()
            if (ids.size != ids.toSet().size) invalidOutput("Duplicate $id in $array")
        }
        return TaskOutboxMessage(
            eventId = eventId,
            eventType = type,
            schemaVersion = NutritionEventTypes.SCHEMA_VERSION,
            destinationKey = if (refinement) properties.kafka.portionRefinementCompletedDestination else properties.kafka.analysisCompletedDestination,
            partitionKey = meal.captureSessionId.toString(),
            payload = envelope,
        )
    }

    override fun failedEvent(
        command: TaskExecution,
        category: FailureCategory,
        code: String,
        message: String,
    ): TaskOutboxMessage {
        require(command.taskTypeCode == MEAL_ANALYSIS_TASK_TYPE) { "Meal adapter cannot handle ${command.taskTypeCode}" }
        val meal = context(command.contextManifest)
        val eventId = UUID.randomUUID()
        val payload = objectMapper.createObjectNode()
            .put("task_id", command.taskId.toString())
            .put("capture_session_id", meal.captureSessionId.toString())
            .put("meal_id", meal.mealId)
            .put("error_code", code)
            .put("failure_category", category.wireValue)
            .put("retryable", category.retryable)
            .put("error_summary", message.take(500))
        if (meal.analysisMode == AnalysisModes.REFINEMENT) payload.put("analysis_mode", meal.analysisMode)
        return TaskOutboxMessage(
            eventId = eventId,
            eventType = NutritionEventTypes.ANALYSIS_FAILED,
            schemaVersion = NutritionEventTypes.SCHEMA_VERSION,
            destinationKey = properties.kafka.analysisFailedDestination,
            partitionKey = meal.captureSessionId.toString(),
            payload = integrationEnvelope(command, eventId, NutritionEventTypes.ANALYSIS_FAILED, payload),
        )
    }

    override fun reviewRequiredEvent(command: TaskExecution, reasonCode: String, message: String): TaskOutboxMessage {
        require(command.taskTypeCode == MEAL_ANALYSIS_TASK_TYPE) { "Meal adapter cannot handle ${command.taskTypeCode}" }
        require(reasonCode.matches(Regex("^[A-Z0-9_]{1,64}$"))) { "Review reason code must be a wire-safe token" }
        require(message.isNotBlank()) { "Review message must not be blank" }
        val meal = context(command.contextManifest)
        if (meal.analysisMode == AnalysisModes.REFINEMENT) {
            throw TaskExecutionException(reasonCode, FailureCategory.PERMANENT, message)
        }
        val eventId = UUID.randomUUID()
        val payload = objectMapper.valueToTree<JsonNode>(
            NutritionAnalysisReviewRequiredPayload(
                taskId = command.taskId,
                captureSessionId = meal.captureSessionId,
                mealId = meal.mealId,
                reasonCode = reasonCode.take(64),
                message = message.take(500),
            ),
        )
        return TaskOutboxMessage(
            eventId = eventId,
            eventType = NutritionEventTypes.ANALYSIS_REVIEW_REQUIRED,
            schemaVersion = NutritionEventTypes.SCHEMA_VERSION,
            destinationKey = properties.kafka.analysisReviewRequiredDestination,
            partitionKey = meal.captureSessionId.toString(),
            payload = integrationEnvelope(command, eventId, NutritionEventTypes.ANALYSIS_REVIEW_REQUIRED, payload),
        )
    }

    private fun integrationEnvelope(
        command: TaskExecution,
        eventId: UUID,
        eventType: String,
        payload: JsonNode,
    ): JsonNode {
        val envelope = objectMapper.createObjectNode()
            .put("event_id", eventId.toString())
            .put("event_type", eventType)
            .put("occurred_at", java.time.Instant.now().toString())
            .put("producer", "HealthMind")
            .put("trace_id", command.traceId)
            .put("subject_id", command.subjectId?.toString())
            .put("aggregate_type", command.aggregateType)
            .put("aggregate_id", command.aggregateId)
            .put("schema_version", NutritionEventTypes.SCHEMA_VERSION)
        envelope.set("payload", payload)
        return envelope
    }

    private fun eventSchema(name: String): String =
        requireNotNull(javaClass.getResourceAsStream("/schema/$name.schema.json")).bufferedReader(Charsets.UTF_8).use { it.readText() }

    private fun invalidOutput(message: String): Nothing =
        throw TaskExecutionException("OUTPUT_CONTRACT_INVALID", FailureCategory.CONTRACT, message)

    data class MealContext(val captureSessionId: UUID, val mealId: Long, val analysisMode: String = AnalysisModes.FULL)

    data class TaskSubmission(val taskTypeCode: String, val contextManifest: String, val requiredTool: RequiredToolSnapshot? = null)

    companion object {
        const val MEAL_ANALYSIS_TASK_TYPE = "nutrition.meal_analysis"
        val REFINEMENT_TOOL = RequiredToolSnapshot("nutrimemo.capture_context.get", 1, 2)
    }
}
