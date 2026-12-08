package cn.esuny.nutrimemo.config

import cn.esuny.contracts.integration.v1.NutritionEventTypes
import cn.esuny.nutrimemo.integration.CanonicalEventJson
import cn.esuny.nutrimemo.integration.NutritionAnalysisResultService
import cn.esuny.nutrimemo.integration.NutritionResultRepository
import cn.esuny.nutrimemo.integration.UnrecoverableResultEventException
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DataSourceTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.ObjectMapper
import java.util.UUID
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

internal fun verifyPortionResultWriteback(jdbc: JdbcTemplate) {
    val session = UUID.randomUUID()
    val user = UUID.randomUUID()
    val tx = TransactionTemplate(DataSourceTransactionManager(requireNotNull(jdbc.dataSource)))
    val resultRepo = NutritionResultRepository(jdbc)
    val nutrition = NutriRepository(jdbc)
    val service = NutritionAnalysisResultService(resultRepo, nutrition, SnowflakeIdGenerator(), CanonicalEventJson(ObjectMapper()))
    fun checkRow(sql: String, vararg args: Any) =
        assertEquals(true, jdbc.queryForObject(sql, Boolean::class.javaObjectType, *args))
    jdbc.update("""INSERT INTO nutri.meal_capture_sessions(capture_session_id,user_id,client_request_id,timezone,expires_at)
        VALUES(?,?,?,'UTC',now())""", session, user, UUID.randomUUID())
    jdbc.update("""INSERT INTO nutri.meal_records(meal_id,capture_session_id,user_id,meal_type,consumed_at,timezone,local_date)
        VALUES(17,?,?,'dinner',now(),'UTC',current_date)""", session, user)
    jdbc.update("""INSERT INTO nutri.meal_capture_images(image_id,capture_session_id,slot_no,bucket,object_key,
        content_type,content_length,status,confirmed_at) VALUES(71,?,1,'test','before-test','image/png',1,'confirmed',now()),
        (72,?,2,'test','after-test','image/png',1,'confirmed',now())""", session, session)
    fun event(type: String, trace: String, fields: String) = """{"event_id":"${UUID.randomUUID()}","event_type":"$type",
        "schema_version":"1.0","occurred_at":"2026-12-01T12:00:00Z","producer":"HealthMind","trace_id":"$trace",
        "subject_id":"$user","aggregate_type":"meal","aggregate_id":"17","payload":{"meal_id":17,
        "capture_session_id":"$session","task_id":"${UUID.randomUUID()}",$fields}}"""
    val full = event(NutritionEventTypes.ANALYSIS_COMPLETED, "initial", """
        "overall_confidence":0.9,"result_version":1,"items":[{"name":"Rice","weight_grams":80,"confidence":0.9,
        "nutrients":[{"code":"ENERGY_KCAL","value":100}]}],"image_stages":[{"image_id":71,"stage":"before_meal"}]""")
    tx.executeWithoutResult { service.process(full) }
    checkRow("SELECT ai_detected_stage='before_meal' FROM nutri.meal_capture_images WHERE image_id=71")
    val item = jdbc.queryForObject("SELECT item_id FROM nutri.meal_items WHERE meal_id=17", Long::class.javaObjectType)!!
    fun report() = jdbc.queryForObject("SELECT to_jsonb(r)::text FROM nutri.meal_analysis_reports r WHERE meal_id=17", String::class.java)
    val originalReport = report()
    fun queueRound(): String {
        val id = UUID.randomUUID()
        tx.executeWithoutResult {
            jdbc.update("UPDATE nutri.meal_records SET portion_refinement_status='queued' WHERE meal_id=17")
            jdbc.update("""INSERT INTO nutri.integration_outbox(event_id,aggregate_id,event_type,status,published_at,payload) VALUES(?,?,
                'nutrition.capture.ready.v1','published',now(),jsonb_build_object('trace_id',?::text,
                'payload',jsonb_build_object('analysis_mode','portion_refinement')))""", id, session, id.toString())
        }
        return id.toString()
    }
    fun success(trace: String, leftover: String, id: Long = item) = event(NutritionEventTypes.PORTION_REFINEMENT_COMPLETED, trace,
        """"result_version":1,"overall_confidence":0.7,"no_after_meal_image_detected":false,
        "image_stages":[{"image_id":72,"stage":"after_meal"}],"item_portions":[{"item_id":$id,
        "leftover_weight_grams":$leftover,"estimated_consumed_ratio":0.01,"confidence":0.8}]""")
    fun refine(raw: String) = tx.executeWithoutResult { service.processRefinement(raw) }
    fun checkNutrition(ratio: String, amount: String, weight: String, source: String) {
        checkRow("""SELECT i.item_id=? AND display_name='Rice' AND estimated_weight_g=80 AND base_amount=100
            AND consumed_ratio=?::numeric AND consumed_weight_g=?::numeric AND ratio_source=? AND amount=?::numeric
            FROM nutri.meal_items i JOIN nutri.meal_item_nutrient_values v USING(item_id) WHERE i.meal_id=17""",
            item, ratio, weight, source, amount)
        checkRow("SELECT total_amount=?::numeric FROM nutri.meal_nutrition_values WHERE meal_id=17", amount)
        checkRow("""SELECT total_amount=?::numeric FROM nutri.daily_nutrition_summaries s
            JOIN nutri.daily_nutrition_values v USING(summary_id) WHERE s.user_id=?""", amount, user)
        checkRow("SELECT analysis_status='completed' FROM nutri.meal_records WHERE meal_id=17")
        assertEquals(originalReport, report())
    }
    fun checkBasis(expected: String) =
        assertEquals(expected, jdbc.queryForObject("SELECT portion_basis FROM nutri.meal_records WHERE meal_id=17", String::class.java))
    checkBasis("before_only")
    val firstTrace = queueRound()
    val first = success(firstTrace, "20")
    refine(first)
    checkNutrition("0.75", "75", "60", "ai_before_after")
    checkBasis("before_after")
    checkRow("SELECT ai_detected_stage='after_meal' FROM nutri.meal_capture_images WHERE image_id=72")
    checkRow("SELECT portion_refinement_status='completed' FROM nutri.meal_records WHERE meal_id=17")

    jdbc.update("UPDATE nutri.meal_records SET diners_count=3,portion_basis='before_only' WHERE meal_id=17")
    val groupTrace = queueRound()
    refine(first)
    refine(success(firstTrace, "0"))
    checkRow("SELECT portion_refinement_status='queued' FROM nutri.meal_records WHERE meal_id=17")
    refine(success(groupTrace, "40"))
    checkBasis("before_only")
    checkRow("SELECT ai_consumed_ratio=0.5 AND leftover_weight_g=40 FROM nutri.meal_items WHERE item_id=?", item)
    checkNutrition("0.75", "75", "60", "ai_before_after")

    jdbc.update("UPDATE nutri.meal_records SET diners_count=1,portion_basis='manual' WHERE meal_id=17")
    refine(success(queueRound(), "16"))
    checkNutrition("0.8", "80", "64", "ai_before_after")
    checkBasis("manual")
    assertEquals(true, resultRepo.hasManualOrCorrectedItems(17))
    jdbc.update("UPDATE nutri.meal_items SET ratio_source='user_adjusted',user_corrected=true WHERE item_id=?", item)
    refine(success(queueRound(), "10"))
    checkRow("SELECT ai_consumed_ratio=0.875 AND leftover_weight_g=10 FROM nutri.meal_items WHERE item_id=?", item)
    checkNutrition("0.8", "80", "64", "user_adjusted")
    fun itemSnapshot() = jdbc.queryForObject("SELECT to_jsonb(i)::text FROM nutri.meal_items i WHERE item_id=?", String::class.java, item)
    val originalItem = itemSnapshot()
    val noAfter = event(NutritionEventTypes.PORTION_REFINEMENT_COMPLETED, queueRound(), """
        "result_version":1,"overall_confidence":0.4,"no_after_meal_image_detected":true,
        "image_stages":[{"image_id":72,"stage":"unclear"}],"item_portions":[]""")
    refine(noAfter)
    checkRow("SELECT portion_refinement_status='failed' AND portion_refinement_message IS NOT NULL FROM nutri.meal_records WHERE meal_id=17")
    checkRow("SELECT ai_detected_stage='unclear' FROM nutri.meal_capture_images WHERE image_id=72")
    val failure = event(NutritionEventTypes.ANALYSIS_FAILED, queueRound(), """
        "analysis_mode":"portion_refinement","error_code":"AGENT_FAILED","failure_category":"permanent",
        "retryable":false,"error_summary":"Refinement failed" """)
    tx.executeWithoutResult { service.process(failure) }
    checkRow("SELECT portion_refinement_status='failed' AND portion_refinement_message='Refinement failed' FROM nutri.meal_records WHERE meal_id=17")
    val invalid = success(queueRound(), "20", item + 1)
    tx.executeWithoutResult { assertFailsWith<UnrecoverableResultEventException> { service.processRefinement(invalid) } }
    checkRow("SELECT ai_detected_stage='unclear' FROM nutri.meal_capture_images WHERE image_id=72")
    checkRow("SELECT count(*)=1 FROM nutri.analysis_result_dead_letters WHERE attempted_meal_id=17")
    checkRow("SELECT portion_refinement_status='failed' FROM nutri.meal_records WHERE meal_id=17")
    assertEquals(originalItem, itemSnapshot())
    checkNutrition("0.8", "80", "64", "user_adjusted")
    checkBasis("manual")
}
