"""Freeze externally significant prompt and output schemas before restructuring."""

import hashlib
import json

from nutriathena_agent.meal.contract import MealAnalysis, NeedsReview
from nutriathena_agent.meal.prompt import build_system_prompt


def test_prompt_assembly_preserves_the_approved_skill_bundle():
    assert hashlib.sha256(build_system_prompt().encode()).hexdigest() == (
        "f1b8a53ec7e40d30cbc1bc612539dcc7c8dcfb04a99134d63a793561fb7960be"
    )


def test_success_result_schema_preserves_legacy_shape_except_optional_stages():
    current = MealAnalysis.model_json_schema()
    assert "image_stages" not in current["required"]
    assert current["properties"].pop("image_stages")
    assert current["$defs"].pop("ImageStage")
    schema = json.dumps(current, sort_keys=True)
    assert hashlib.sha256(schema.encode()).hexdigest() == (
        "0be46eefb1bf50645fa377cce6032fcc4e7a505f89c37a469a85788ea39d2a5b"
    )


def test_review_result_schema_is_unchanged():
    schema = json.dumps(NeedsReview.model_json_schema(), sort_keys=True)
    assert hashlib.sha256(schema.encode()).hexdigest() == (
        "8608cf9d5139cee8ef585c462055fce1ccee3bb7e76b696702abb0fd52feba15"
    )
