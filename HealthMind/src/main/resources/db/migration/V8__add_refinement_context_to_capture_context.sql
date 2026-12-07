-- Update the capture response used for future registrations, not pinned releases.
SET search_path TO healthmind, public;

DO $$
DECLARE
    updated_rows INTEGER;
BEGIN
    UPDATE healthmind.ai_tool_definitions
       SET response_schema_version = '1.2',
           response_schema = $tool${
             "type": "object",
             "additionalProperties": false,
             "required": ["capture_session_id", "meal_id", "meal_type", "consumed_at", "timezone", "image_urls", "analysis_mode", "existing_items"],
             "properties": {
               "capture_session_id": {"type":"string","format":"uuid"},
               "meal_id": {"type":"integer"},
               "meal_type": {"type":"string"},
               "consumed_at": {"type":"string","format":"date-time"},
               "timezone": {"type":"string"},
               "notes": {"type":["string","null"],"maxLength":1000},
               "analysis_mode": {"enum":["full_analysis","portion_refinement"]},
               "image_urls": {
                 "type":"array", "minItems":1, "maxItems":10,
                 "items": {
                   "type":"object", "additionalProperties":false,
                   "required":["content_type","content_length","url","expires_in_seconds","image_id","upload_round","ai_detected_stage"],
                   "properties": {
                     "content_type":{"type":"string"},
                     "content_length":{"type":"integer","minimum":1},
                     "captured_at":{"type":["string","null"],"format":"date-time"},
                     "url":{"type":"string","format":"uri"},
                     "expires_in_seconds":{"type":"integer","minimum":1},
                     "image_id":{"type":"integer","minimum":1},
                     "upload_round":{"type":"integer","minimum":1},
                     "ai_detected_stage":{"enum":["before_meal","after_meal","unclear",null]}
                   }
                 }
               },
               "existing_items": {
                 "type":"array",
                 "items": {
                   "type":"object", "additionalProperties":false,
                   "required":["item_id","display_name","serving_weight_g"],
                   "properties": {
                     "item_id":{"type":"integer","minimum":1},
                     "display_name":{"type":"string","minLength":1,"maxLength":150},
                     "serving_weight_g":{"type":"number","exclusiveMinimum":0}
                   }
                 }
               }
             },
             "if":{"properties":{"analysis_mode":{"const":"portion_refinement"}}},
             "then":{"properties":{"existing_items":{"minItems":1}}},
             "else":{"properties":{"existing_items":{"maxItems":0}}}
           }$tool$::jsonb,
           response_schema_sha256 = 'd69cb565dd2d84f8f3cdfd271d18869340684d463adcd2a1ba9e7cf11a0710cd'
     WHERE tool_code = 'nutrimemo.capture_context.get';

    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    IF updated_rows <> 1 THEN
        RAISE EXCEPTION 'V8 expected exactly one nutrimemo.capture_context.get definition, updated %', updated_rows;
    END IF;
END $$;
