package cn.esuny.contracts.integration.v1

import com.fasterxml.jackson.databind.ObjectMapper
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule
import com.fasterxml.jackson.module.kotlin.registerKotlinModule
import java.time.Instant
import java.util.UUID
import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

class IntegrationEventsTest {
    private val mapper = ObjectMapper().registerKotlinModule().registerModule(JavaTimeModule())

    @Test
    fun `legacy ready and failed keep their wire shapes and missing mode means full`() {
        val id = UUID.randomUUID()
        val ready = """{"capture_session_id":"$id","meal_id":3}"""
        val old = mapper.readValue(ready, NutritionCaptureReadyPayload::class.java)
        assertEquals(AnalysisModes.FULL, AnalysisModes.effective(old.analysisMode))
        assertEquals(mapper.readTree(ready), mapper.readTree(mapper.writeValueAsString(old)))
        val failure = """{"task_id":"$id","capture_session_id":"$id","meal_id":3,"error_code":"FAIL","failure_category":"permanent","retryable":false,"error_summary":"failed"}"""
        val failed = mapper.readValue(failure, NutritionAnalysisFailedPayload::class.java)
        assertEquals(mapper.readTree(failure), mapper.readTree(mapper.writeValueAsString(failed)))
        assertTrue(mapper.writeValueAsString(failed.copy(analysisMode = AnalysisModes.REFINEMENT)).contains("\"analysis_mode\":\"portion_refinement\""))
        assertFailsWith<IllegalArgumentException> { old.copy(analysisMode = "other") }
    }

    @Test
    fun `refinement updates reference existing ids only and require consistent image evidence`() {
        val id = UUID.randomUUID()
        val portion = RefinedItemPortion(2, 50.toBigDecimal(), "0.75".toBigDecimal(), 1.toBigDecimal())
        val stage = DetectedImageStage(3, "after_meal")
        val result = NutritionPortionRefinementCompletedPayload(id, id, 4, 1, 1.toBigDecimal(), false, listOf(portion), listOf(stage))
        val wire = mapper.writeValueAsString(result)
        assertEquals(result, mapper.readValue(wire, NutritionPortionRefinementCompletedPayload::class.java))
        assertEquals(setOf("item_id","leftover_weight_grams","estimated_consumed_ratio","confidence"),
            mapper.readTree(wire)["item_portions"][0].fieldNames().asSequence().toSet())
        assertFailsWith<IllegalArgumentException> { result.copy(noAfterMealImageDetected = true) }
        assertFailsWith<IllegalArgumentException> { result.copy(itemPortions = listOf(portion, portion)) }
        assertFailsWith<IllegalArgumentException> { result.copy(imageStages = listOf(stage, stage.copy(stage = "before_meal"))) }
        assertFailsWith<IllegalArgumentException> { stage.copy(stage = "other") }
        assertFailsWith<IllegalArgumentException> { portion.copy(estimatedConsumedRatio = 2.toBigDecimal()) }
        val noAfter = result.copy(imageStages = listOf(stage.copy(stage = "unclear")), itemPortions = emptyList(), noAfterMealImageDetected = true)
        assertTrue(mapper.readTree(mapper.writeValueAsString(noAfter))["no_after_meal_image_detected"].asBoolean())
    }

    @Test
    fun `old completion round trips without portion keys and new fields use wire names`() {
        val old = """{"task_id":"00000000-0000-0000-0000-000000000001","capture_session_id":"00000000-0000-0000-0000-000000000002","meal_id":1,"result_version":1,"overall_confidence":1,"items":[{"name":"rice","weight_grams":80,"confidence":1,"nutrients":[]}]}"""
        val payload = mapper.readValue(old, NutritionAnalysisCompletedPayload::class.java)
        assertEquals(mapper.readTree(old), mapper.readTree(mapper.writeValueAsString(payload)))
        val item = payload.items.single().copy(leftoverWeightGrams = 20.toBigDecimal(), estimatedConsumedRatio = "0.75".toBigDecimal())
        val new = mapper.readTree(mapper.writeValueAsString(payload.copy(items = listOf(item), portionBasis = "before_after")))
        assertEquals("before_after", new["portion_basis"].asText())
        assertEquals(20, new["items"][0]["leftover_weight_grams"].asInt())
        assertEquals("0.75", new["items"][0]["estimated_consumed_ratio"].asText())
        assertFailsWith<IllegalArgumentException> { item.copy(estimatedConsumedRatio = "1.1".toBigDecimal()) }
        assertFailsWith<IllegalArgumentException> { item.copy(leftoverWeightGrams = (-1).toBigDecimal()) }
        assertFailsWith<IllegalArgumentException> { payload.copy(portionBasis = "manual") }
    }

    @Test
    fun `serializes public fields as snake case`() {
        val event = IntegrationEvent(
            eventId = UUID.fromString("b8da3ce9-a537-40fd-a94b-9146162158ac"),
            eventType = NutritionEventTypes.CAPTURE_READY,
            occurredAt = Instant.parse("2026-08-29T00:00:00Z"),
            producer = "NutriMemo",
            traceId = "trace-1",
            subjectId = UUID.fromString("ce9cb0fe-0c58-4a66-9f7e-a25c788520dc"),
            aggregateType = "meal",
            aggregateId = "12",
            payload = NutritionCaptureReadyPayload(UUID.fromString("6078e44f-4d34-424a-af6d-fe2ad886ae84"), 12),
        )

        val json = mapper.writeValueAsString(event)
        assertTrue(json.contains("\"capture_session_id\":\"6078e44f-4d34-424a-af6d-fe2ad886ae84\""))
        assertTrue(json.contains("\"schema_version\":\"1.0\""))
        assertFalse(json.contains("captureSessionId"))
    }

    @Test
    fun `review required payload is non retryable and snake case`() {
        val payload = NutritionAnalysisReviewRequiredPayload(
            taskId = UUID.fromString("b03e399d-b160-48ed-b9fa-9de1a22cbb19"),
            captureSessionId = UUID.fromString("394898bc-dca6-42f9-9423-4482db2e6329"),
            mealId = 42,
            reasonCode = "IMAGE_UNAVAILABLE",
            message = "No confirmed image can be analysed",
        )

        val json = mapper.writeValueAsString(payload)

        assertTrue(json.contains("\"task_id\":\"b03e399d-b160-48ed-b9fa-9de1a22cbb19\""))
        assertTrue(json.contains("\"capture_session_id\":\"394898bc-dca6-42f9-9423-4482db2e6329\""))
        assertTrue(json.contains("\"reason_code\":\"IMAGE_UNAVAILABLE\""))
        assertTrue(json.contains("\"retryable\":false"))
        assertFalse(json.contains("captureSessionId"))
    }
}
