package cn.esuny.nutrimemo.integration

import cn.esuny.contracts.integration.v1.AnalysisModes
import cn.esuny.contracts.integration.v1.NutritionEventTypes
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import tools.jackson.databind.ObjectMapper
import tools.jackson.databind.node.ObjectNode
import java.time.LocalDate
import java.util.UUID
import kotlin.test.assertFailsWith

class PortionRefinementResultServiceTest {
    private val repo = mockk<NutritionResultRepository>(relaxed = true)
    private val nutrition = mockk<NutriRepository>(relaxed = true)
    private val mapper = ObjectMapper()
    private val service = NutritionAnalysisResultService(repo, nutrition, mockk<SnowflakeIdGenerator>(relaxed = true), CanonicalEventJson(mapper))
    private val session = UUID.randomUUID()
    private val subject = UUID.randomUUID()
    private val meal = NutritionResultRepository.ResultMeal(17, session, subject, LocalDate.of(2026, 12, 1),
        "completed", "active", refinementStatus = "analysing")

    @BeforeEach
    fun setup() {
        every { repo.startInbox(any(), any(), any()) } returns true
        every { repo.lockMeal(session, 17) } returns meal
        every { repo.latestRequest(session) } returns NutritionResultRepository.CaptureRequest("round-2", AnalysisModes.REFINEMENT)
        every { repo.lockConfirmedImageIds(session) } returns setOf(11, 12)
        every { repo.lockPortionBaselines(17) } returns mapOf(101L to NutritionResultRepository.PortionBaseline("80".toBigDecimal(), "default_full"))
    }

    private fun refinement() = mapper.readTree("""{
        "event_id":"${UUID.randomUUID()}","event_type":"${NutritionEventTypes.PORTION_REFINEMENT_COMPLETED}",
        "schema_version":"1.0","occurred_at":"2026-12-01T10:00:00Z","producer":"HealthMind",
        "trace_id":"round-2","subject_id":"$subject","aggregate_type":"meal","aggregate_id":"17",
        "payload":{"task_id":"${UUID.randomUUID()}","capture_session_id":"$session","meal_id":17,
        "result_version":1,"overall_confidence":0.8,"no_after_meal_image_detected":false,
        "image_stages":[{"image_id":12,"stage":"after_meal"}],
        "item_portions":[{"item_id":101,"leftover_weight_grams":20,"estimated_consumed_ratio":0.1,"confidence":0.8}]}
        }""") as ObjectNode

    @Test
    fun `derived suggestion only changes personal consumption for untouched single diners`() {
        listOf(1 to "default_full", 3 to "diners_default", 1 to "user_adjusted").forEach { (diners, source) ->
            every { repo.lockMeal(session, 17) } returns meal.copy(dinersCount = diners)
            every { repo.lockPortionBaselines(17) } returns mapOf(101L to NutritionResultRepository.PortionBaseline("80".toBigDecimal(), source))
            service.processRefinement(refinement().toString())
        }
        verify(exactly = 1) { repo.writePortion(17, 101, "20".toBigDecimal(), "0.7500".toBigDecimal(), true) }
        verify(exactly = 2) { repo.writePortion(17, 101, "20".toBigDecimal(), "0.7500".toBigDecimal(), false) }
        verify(exactly = 1) { repo.finishRefinement(17, "completed", "已更新 1 道菜的食用比例") }
        verify(exactly = 2) { repo.finishRefinement(17, "completed", "已为 1 道菜提供食用比例建议，实际摄入未变") }
        verify(exactly = 1) { repo.promoteBeforeOnlyBasis(17) }
        verify(exactly = 1) { nutrition.recalculateMeal(17) }
        verify(exactly = 1) { nutrition.recalculateDaily(subject, meal.localDate, any()) }
        verify(exactly = 0) { nutrition.replaceAiItems(any(), any(), any()) }
        verify(exactly = 0) { repo.saveReport(any()) }
    }

    @Test
    fun `mixed refinement reports applied and suggested dishes separately`() {
        val baseline = NutritionResultRepository.PortionBaseline("80".toBigDecimal(), "default_full")
        every { repo.lockPortionBaselines(17) } returns mapOf(101L to baseline, 102L to baseline.copy(ratioSource = "user_adjusted"))
        val event = refinement()
        val portions = (event.path("payload") as ObjectNode).withArray("item_portions")
        portions.add((portions[0] as ObjectNode).deepCopy().put("item_id", 102))
        service.processRefinement(event.toString())
        verify { repo.finishRefinement(17, "completed", "已更新 1 道菜的食用比例，另有 1 道菜仅提供建议") }
        verify(exactly = 1) { repo.promoteBeforeOnlyBasis(17) }
    }

    @Test
    fun `stale rounds terminal states and unrelated traces never change any business data`() {
        service.processRefinement(refinement().put("trace_id", "previous-round").toString())
        listOf(meal.copy(refinementStatus = "completed"), meal.copy(refinementStatus = "failed"),
            meal.copy(status = "deleted"), meal.copy(analysisStatus = "failed")).forEach {
            every { repo.lockMeal(session, 17) } returns it
            service.processRefinement(refinement().toString())
        }
        verify(exactly = 5) { repo.completeInbox(any()) }
        verify(exactly = 0) { repo.writePortion(any(), any(), any(), any(), any()) }
        verify(exactly = 0) { repo.updateStages(any(), any()) }
        verify(exactly = 0) { repo.finishRefinement(any(), any(), any()) }
    }

    @Test
    fun `inconsistent flags invalid IDs foreign records and unknown fields fail before business writes`() {
        val mutations: List<(ObjectNode) -> Unit> = listOf(
            { it.put("no_after_meal_image_detected", true) },
            { it.withArray("item_portions").add(it.withArray("item_portions")[0].deepCopy()) },
            { it.withArray("image_stages").add(it.withArray("image_stages")[0].deepCopy()) },
            { (it.withArray("item_portions")[0] as ObjectNode).put("item_id", 102) },
            { (it.withArray("image_stages")[0] as ObjectNode).put("image_id", 13) },
            { (it.withArray("image_stages")[0] as ObjectNode).put("image_id", "12") },
            { (it.withArray("item_portions")[0] as ObjectNode).put("leftover_weight_grams", -1) },
            { (it.withArray("item_portions")[0] as ObjectNode).put("base_amount", 9) },
            { it.put("items", "not permitted") },
        )
        mutations.forEach { mutation ->
            val event = refinement()
            mutation(event.path("payload") as ObjectNode)
            assertFailsWith<UnrecoverableResultEventException> { service.processRefinement(event.toString()) }
        }
        verify(exactly = mutations.size) { repo.finishRefinement(17, "failed", any()) }
        verify(exactly = mutations.size) { repo.failInbox(any(), any()) }
        verify(exactly = 0) { repo.updateStages(any(), any()) }
        verify(exactly = 0) { repo.writePortion(any(), any(), any(), any(), any()) }
        verify(exactly = 0) { repo.saveReport(any()) }
    }

    @Test
    fun `no after images records stages and failure only`() {
        val event = refinement()
        val payload = event.path("payload") as ObjectNode
        payload.put("no_after_meal_image_detected", true)
        payload.withArray("item_portions").removeAll()
        (payload.withArray("image_stages")[0] as ObjectNode).put("stage", "unclear")
        service.processRefinement(event.toString())
        verify { repo.finishRefinement(17, "failed", any()) }
        verify(exactly = 0) { repo.promoteBeforeOnlyBasis(any()) }
        verify { repo.updateStages(session, mapOf(12L to "unclear")) }
        verify(exactly = 0) { repo.writePortion(any(), any(), any(), any(), any()) }
        verify(exactly = 0) { repo.saveReport(any()) }
    }

    @Test
    fun `untrusted or wrong-subject refinement events only enter dead letter`() {
        listOf(refinement().put("producer", "other"), refinement().put("subject_id", UUID.randomUUID().toString())).forEach {
            assertFailsWith<UnrecoverableResultEventException> { service.processRefinement(it.toString()) }
        }
        verify(exactly = 2) { repo.recordDeadLetter(any(), any(), 17, any(), any(), any(), any()) }
        verify(exactly = 0) { repo.finishRefinement(any(), any(), any()) }
        verify(exactly = 0) { repo.saveReport(any()) }
    }

    @Test
    fun `missing failure mode for the current refinement cannot fall through to the full report`() {
        val event = refinement().put("event_type", NutritionEventTypes.ANALYSIS_FAILED)
        assertFailsWith<UnrecoverableResultEventException> { service.process(event.toString()) }
        verify { repo.finishRefinement(17, "failed", "RESULT_MODE_MISMATCH") }
        verify(exactly = 0) { repo.saveReport(any()) }
        verify(exactly = 0) { repo.markFailed(any()) }
    }
}
