package cn.esuny.healthmind.infrastructure.http

import cn.esuny.contracts.integration.v1.AnalysisModes
import cn.esuny.healthmind.application.port.out.InternalContextPort
import cn.esuny.healthmind.application.service.MealTaskAdapter
import cn.esuny.healthmind.infrastructure.config.HealthMindProperties
import cn.esuny.healthmind.infrastructure.database.ToolInvocationRepository
import cn.esuny.healthmind.infrastructure.oauth.ClientCredentialsTokenProvider
import org.springframework.beans.factory.annotation.Qualifier
import org.springframework.stereotype.Component
import org.springframework.web.client.RestClient
import tools.jackson.databind.JsonNode

@Component
class InternalContextClient(
    @Qualifier("internalRestClientBuilder") builder: RestClient.Builder,
    private val tokens: ClientCredentialsTokenProvider,
    private val properties: HealthMindProperties,
    private val mealTaskAdapter: MealTaskAdapter,
) : InternalContextPort {
    private val builder = builder

    override fun getNutritionContext(grant: ToolInvocationRepository.ToolGrant): JsonNode {
        val subjectId = requireNotNull(grant.subjectId) { "Task has no subject_id" }
        return post(
            properties.oauth.orion,
            "/internal/v1/ai-context/nutrition",
            mapOf("subject_id" to subjectId.toString(), "task_id" to grant.taskId.toString()),
        )
    }

    override fun getCaptureContext(grant: ToolInvocationRepository.ToolGrant): JsonNode {
        require(grant.taskTypeCode == MealTaskAdapter.MEAL_ANALYSIS_TASK_TYPE) {
            "Meal capture context is available only to meal-analysis tasks"
        }
        val meal = mealTaskAdapter.context(grant.contextManifest)
        val supportsMode = MealTaskAdapter.REFINEMENT_TOOL.accepts(grant.responseSchemaVersion)
        require(supportsMode || meal.analysisMode == AnalysisModes.FULL) {
            "Portion refinement requires a v1.2-compatible capture context"
        }
        val context = post(
            properties.oauth.nutrimemo,
            "/internal/v1/analysis-context/capture",
            buildMap<String, Any> {
                put("subject_id", requireNotNull(grant.subjectId).toString())
                put("capture_session_id", meal.captureSessionId.toString())
                put("meal_id", meal.mealId)
                put("task_id", grant.taskId.toString())
                put("include_meal_notes", grant.responseSchemaVersion != "1.0")
                if (supportsMode) put("analysis_mode", meal.analysisMode)
            },
        )
        check(!supportsMode || context.path("analysis_mode").asString() == meal.analysisMode) {
            "Capture context does not match the task analysis mode"
        }
        return context
    }

    private fun post(config: HealthMindProperties.OAuth.Client, path: String, body: Any): JsonNode =
        builder.clone().baseUrl(config.baseUrl).build().post().uri(path)
            .header("Authorization", "Bearer ${tokens.token(config)}")
            .body(body)
            .retrieve()
            .body(JsonNode::class.java)
            ?: error("Internal context service returned an empty response")
}
