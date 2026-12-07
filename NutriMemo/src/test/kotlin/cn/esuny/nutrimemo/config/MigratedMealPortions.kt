package cn.esuny.nutrimemo.config

import cn.esuny.nutrimemo.handler.BusinessException
import cn.esuny.nutrimemo.identity.AuthenticatedUser
import cn.esuny.nutrimemo.integration.NutritionResultRepository
import cn.esuny.nutrimemo.model.*
import cn.esuny.nutrimemo.persistence.NutriRepository
import cn.esuny.nutrimemo.service.NutriService
import cn.esuny.nutrimemo.service.SnowflakeIdGenerator
import io.mockk.mockk
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DataSourceTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.math.RoundingMode
import java.util.UUID
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

internal fun verifyMigratedMealPortions(jdbc: JdbcTemplate) {
    val user = AuthenticatedUser(UUID.fromString("00000000-0000-0000-0000-000000000002"))
    val service = NutriService(NutriRepository(jdbc), SnowflakeIdGenerator(), mockk(), mockk(), mockk(), mockk())
    val tx = TransactionTemplate(DataSourceTransactionManager(requireNotNull(jdbc.dataSource)))
    val original = service.meal(user, 1)
    val weight = "123.456".toBigDecimal()
    val base = "47.123456".toBigDecimal()
    val correction = MealCorrectionItemInput(1, "Rice", weight, nutrients = listOf(MealNutrientInput("ENERGY_KCAL", base)),
        consumedRatio = "0.25".toBigDecimal(), isSoloPortion = true)
    val corrected = tx.execute { service.replaceMeal(user, 1,
        MealCorrectionRequest("lunch", original.consumedAt, "UTC", items = listOf(correction))) }!!
    assertEquals("manual", corrected.portionBasis)
    assertEquals("11.780864".toBigDecimal(), corrected.nutrients.single().amount)
    fun patch(vararg items: MealItemPortionPatch, diners: Int? = null) =
        tx.execute { service.patchMealPortions(user, 1, MealPortionsPatchRequest(diners, items.toList())) }!!
    for (raw in listOf("0.5", "1.5", "1", "3", "0")) {
        val ratio = raw.toBigDecimal()
        val updated = patch(MealItemPortionPatch(1, ratio), diners = 4)
        val dish = updated.items.single()
        val expected = (base * ratio).setScale(6, RoundingMode.HALF_UP)
        assertEquals(4, updated.dinersCount)
        assertEquals(base, dish.baseNutrients.single().amount)
        assertEquals(weight, dish.estimatedWeightG)
        assertEquals((weight * ratio).setScale(3, RoundingMode.HALF_UP), dish.consumedWeightG)
        assertTrue(dish.isSoloPortion && dish.userCorrected)
        assertEquals("user_adjusted", dish.ratioSource)
        assertEquals(expected, dish.nutrients.single().amount)
        assertEquals(expected, updated.nutrients.single().amount)
        assertEquals(expected, service.dailySummary(user, original.localDate).nutrients.single().amount)
    }
    val valid = MealItemPortionPatch(1, "1".toBigDecimal())
    listOf(valid, valid.copy(itemId = 999), valid.copy(consumedRatio = "3.0001".toBigDecimal()),
        valid.copy(consumedRatio = "-0.01".toBigDecimal())).forEach {
        assertFailsWith<BusinessException> { patch(valid, it, diners = 2) }
    }
    assertEquals(4, service.meal(user, 1).dinersCount)
    assertEquals(0, service.meal(user, 1).nutrients.single().amount.signum())
    val cleared = tx.execute { service.replaceMeal(user, 1,
        MealCorrectionRequest("lunch", original.consumedAt, "UTC", items = emptyList())) }!!
    assertTrue(cleared.items.isEmpty())
    assertTrue(NutritionResultRepository(jdbc).hasManualOrCorrectedItems(1))
    verifyPortionResultWriteback(jdbc)
}
