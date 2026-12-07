ALTER TABLE nutri.meal_records
    ADD COLUMN diners_count SMALLINT NOT NULL DEFAULT 1 CHECK (diners_count BETWEEN 1 AND 50),
    ADD COLUMN portion_basis VARCHAR(24) NOT NULL DEFAULT 'before_only'
        CHECK (portion_basis IN ('before_only', 'before_after', 'manual'));

ALTER TABLE nutri.meal_items
    ADD COLUMN leftover_weight_g NUMERIC(12,3) CHECK (leftover_weight_g >= 0),
    ADD COLUMN ai_consumed_ratio NUMERIC(6,4) CHECK (ai_consumed_ratio BETWEEN 0 AND 1),
    ADD COLUMN consumed_ratio NUMERIC(6,4) NOT NULL DEFAULT 1.0000
        CHECK (consumed_ratio BETWEEN 0 AND 3.0000),
    ADD COLUMN consumed_weight_g NUMERIC(12,3) CHECK (consumed_weight_g >= 0),
    ADD COLUMN ratio_source VARCHAR(24) NOT NULL DEFAULT 'default_full'
        CHECK (ratio_source IN ('default_full', 'diners_default', 'ai_before_after', 'user_adjusted')),
    ADD COLUMN is_solo_portion BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE nutri.meal_items
SET consumed_weight_g = estimated_weight_g
WHERE estimated_weight_g IS NOT NULL AND consumed_weight_g IS NULL;

ALTER TABLE nutri.meal_item_nutrient_values
    ADD COLUMN base_amount NUMERIC(18,6) CHECK (base_amount >= 0);

UPDATE nutri.meal_item_nutrient_values
SET base_amount = amount
WHERE base_amount IS NULL;

ALTER TABLE nutri.meal_item_nutrient_values
    ALTER COLUMN base_amount SET NOT NULL;
