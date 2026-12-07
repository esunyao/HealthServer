ALTER TABLE nutri.meal_capture_images
    ADD COLUMN upload_round SMALLINT NOT NULL DEFAULT 1 CHECK (upload_round >= 1),
    ADD COLUMN ai_detected_stage VARCHAR(16)
        CHECK (ai_detected_stage IN ('before_meal', 'after_meal', 'unclear'));

ALTER TABLE nutri.meal_records
    ADD COLUMN portion_refinement_status VARCHAR(16) NOT NULL DEFAULT 'idle'
        CHECK (portion_refinement_status IN ('idle', 'queued', 'analysing', 'completed', 'failed')),
    ADD COLUMN portion_refinement_message VARCHAR(500);
