package cn.esuny.nutrimemo.config

import org.flywaydb.core.Flyway
import org.junit.jupiter.api.Assumptions.assumeTrue
import org.junit.jupiter.api.Test
import org.springframework.dao.DataIntegrityViolationException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DriverManagerDataSource
import java.math.BigDecimal
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith

class PortionMigrationIntegrationTest {
    @Test
    fun `V4 backfills nutrition and V5 preserves completed meals during refinement`() {
        val url = System.getenv("NUTRIMEMO_TEST_JDBC_URL").orEmpty()
        assumeTrue(url.isNotBlank(), "需要显式提供隔离的 PostgreSQL 测试数据库")
        val source = DriverManagerDataSource(
            url,
            System.getenv("NUTRIMEMO_TEST_JDBC_USER") ?: "postgres",
            System.getenv("NUTRIMEMO_TEST_JDBC_PASSWORD").orEmpty(),
        )
        val jdbc = JdbcTemplate(source)
        check(jdbc.queryForObject("SELECT to_regnamespace('nutri') IS NULL", Boolean::class.javaObjectType) == true) {
            "测试需要没有 nutri schema 的一次性数据库"
        }
        Flyway.configure().dataSource(source).schemas("nutri").target("3").load().migrate()
        jdbc.update(
            """
            INSERT INTO nutri.meal_capture_sessions(capture_session_id,user_id,client_request_id,timezone,expires_at)
            VALUES ('00000000-0000-0000-0000-000000000001','00000000-0000-0000-0000-000000000002',
                    '00000000-0000-0000-0000-000000000003','UTC',now())
            """.trimIndent(),
        )
        jdbc.update(
            """
            INSERT INTO nutri.meal_records(meal_id,capture_session_id,user_id,meal_type,consumed_at,timezone,local_date)
            SELECT 1,capture_session_id,user_id,'lunch',now(),'UTC',current_date
            FROM nutri.meal_capture_sessions
            """.trimIndent(),
        )
        jdbc.update(
            """
            INSERT INTO nutri.meal_items(item_id,meal_id,sequence_no,display_name,estimated_weight_g)
            VALUES (1,1,1,'Test weighted item',123.456),(2,1,2,'Test unweighed item',NULL)
            """.trimIndent(),
        )
        jdbc.update(
            """
            INSERT INTO nutri.meal_item_nutrient_values(
                item_id,nutrient_id,nutrient_code_snapshot,nutrient_name_snapshot,unit_snapshot,amount
            )
            SELECT 1,nutrient_id,nutrient_code,nutrient_name,unit,47.123456
            FROM nutri.nutrient_definitions WHERE nutrient_code='ENERGY_KCAL'
            """.trimIndent(),
        )
        assertEquals(1, Flyway.configure().dataSource(source).schemas("nutri").target("4").load().migrate().migrationsExecuted)

        assertEquals(
            true,
            jdbc.queryForObject(
                """
                SELECT diners_count=1 AND portion_basis='before_only' AND consumed_ratio=1.0000
                    AND ratio_source='default_full' AND NOT is_solo_portion
                    AND consumed_weight_g=estimated_weight_g AND leftover_weight_g IS NULL
                    AND ai_consumed_ratio IS NULL AND base_amount=amount AND amount=47.123456
                FROM nutri.meal_records JOIN nutri.meal_items USING (meal_id)
                    JOIN nutri.meal_item_nutrient_values USING (item_id)
                WHERE item_id=1
                """.trimIndent(),
                Boolean::class.javaObjectType,
            ),
        )
        assertEquals(
            true,
            jdbc.queryForObject(
                "SELECT consumed_weight_g IS NULL FROM nutri.meal_items WHERE item_id=2",
                Boolean::class.javaObjectType,
            ),
        )

        val updateRatio = "UPDATE nutri.meal_items SET consumed_ratio=? WHERE item_id=1"
        listOf("0.0000", "3.0000").forEach { raw ->
            val ratio = BigDecimal(raw)
            assertEquals(1, jdbc.update(updateRatio, ratio))
            assertEquals(
                ratio,
                jdbc.queryForObject("SELECT consumed_ratio FROM nutri.meal_items WHERE item_id=1", BigDecimal::class.java),
            )
        }
        listOf("-0.01", "3.0001").forEach { raw ->
            assertFailsWith<DataIntegrityViolationException> { jdbc.update(updateRatio, BigDecimal(raw)) }
        }
        listOf(
            "UPDATE nutri.meal_records SET diners_count=0 WHERE meal_id=1",
            "UPDATE nutri.meal_records SET diners_count=51 WHERE meal_id=1",
            "UPDATE nutri.meal_items SET estimated_weight_g=0 WHERE item_id=1",
            "UPDATE nutri.meal_item_nutrient_values SET base_amount=NULL WHERE item_id=1",
        ).forEach { sql ->
            assertFailsWith<DataIntegrityViolationException> { jdbc.update(sql) }
        }
        verifyRefinementMigration(jdbc)
        verifySupplementalMealFlow(jdbc)
        verifyMigratedMealPortions(jdbc)
    }
}
