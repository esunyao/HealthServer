"""Cross-language wire compatibility using the Agent's existing jsonschema dependency."""
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator


RESOURCES = Path(__file__).resolve().parents[2] / "main" / "resources"
UUID = "00000000-0000-4000-8000-000000000001"
READY = {"capture_session_id": UUID, "meal_id": 1}
RESULT = {**READY, "task_id": UUID, "result_version": 1, "overall_confidence": 1}
STAGE = {"image_id": 1, "stage": "after_meal"}
ITEM = {"item_id": 4, "leftover_weight_grams": 5, "estimated_consumed_ratio": 0.75, "confidence": 1}


def check(kind, payload, valid=True):
    filename = f"nutrition-{kind.replace('_', '-')}-v1.schema.json"
    schema = json.loads((RESOURCES / "schema" / filename).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    domain, action = kind.rsplit("-", 1)
    envelope = dict(event_id=UUID, event_type=f"nutrition.{domain}.{action}.v1", occurred_at="2026-12-07T10:00:00Z",
                    producer="NutriMemo" if kind == "capture-ready" else "HealthMind", trace_id="test",
                    subject_id=UUID, aggregate_type="meal", aggregate_id="1", schema_version="1.0", payload=payload)
    errors = list(Draft202012Validator(schema).iter_errors(envelope))
    if valid != (not errors):
        raise AssertionError((kind, payload, [error.message for error in errors]))


class PortionEventSchemas(unittest.TestCase):
    def test_old_and_new_full_events(self):
        failed = {**READY, "task_id": UUID, "failure_category": "permanent", "retryable": False,
                  "error_code": "NO_IMAGE", "error_summary": "No image"}
        for kind, payload in [("capture-ready", READY), ("analysis-failed", failed)]:
            check(kind, payload)
            for mode in ["full_analysis", "portion_refinement"]:
                check(kind, {**payload, "analysis_mode": mode})
            check(kind, {**payload, "analysis_mode": "unknown"}, False)
        completed = {**RESULT, "items": [{"name": "Rice", "weight_grams": 25, "confidence": 1, "nutrients": []}]}
        check("analysis-completed", completed)
        check("analysis-completed", {**completed, "image_stages": [STAGE]})

    def test_refinement_is_closed_and_no_after_never_writes_items(self):
        kind = "portion_refinement-completed"
        result = {**RESULT, "item_portions": [ITEM], "image_stages": [STAGE], "no_after_meal_image_detected": False}
        check(kind, result)
        no_after = {**result, "no_after_meal_image_detected": True, "item_portions": [],
                    "image_stages": [{**STAGE, "stage": "unclear"}]}
        check(kind, no_after)
        for field in ["name", "base_amount", "nutrients", "weight_grams"]:
            check(kind, {**result, "item_portions": [{**ITEM, field: 7}]}, False)
        check(kind, {**result, "items": []}, False)
        check(kind, {**result, "item_portions": []}, False)
        check(kind, {**no_after, "item_portions": [ITEM]}, False)
        check(kind, {**no_after, "image_stages": [STAGE]}, False)


if __name__ == "__main__":
    unittest.main()
