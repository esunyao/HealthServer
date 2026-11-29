"""Meal contract validation, agent dispatch surface, and prompt assembly tests."""

from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from nutriathena_agent.meal.agent import build_meal_agent
from nutriathena_agent.meal.contract import (
    MealAnalysis,
    NeedsReview,
    parse_meal_result,
    result_dict,
    validate_meal_result,
)
from nutriathena_agent.meal.prompt import build_system_prompt

from .fake_model import ScriptedMealModel


def test_contract_accepts_success_and_review_objects():
    success_payload = {
        "overall_confidence": 0.82,
        "items": [
            {
                "name": "熟米饭",
                "weight_grams": 180,
                "confidence": 0.9,
                "nutrients": [{"code": "ENERGY_KCAL", "value": 209}],
            }
        ],
    }
    success = parse_meal_result(json.dumps(success_payload))
    review = parse_meal_result(
        '{"status":"needs_review","reason_code":"WEIGHT_UNSUPPORTED","message":"重量缺少依据"}'
    )

    assert isinstance(success, MealAnalysis)
    assert isinstance(review, NeedsReview)
    assert result_dict(review)["reason_code"] == "WEIGHT_UNSUPPORTED"
    assert validate_meal_result(success_payload)["overall_confidence"] == 0.82


@pytest.mark.parametrize(
    "payload",
    [
        '{"overall_confidence":0.8,"items":[],"task_id":"not allowed"}',
        '{"overall_confidence":0.8,"items":[{"name":"饭","weight_grams":0,"confidence":0.8,"nutrients":[{"code":"ENERGY_KCAL","value":1}]}]}',
        '{"overall_confidence":0.8,"items":[{"name":"饭","weight_grams":100,"confidence":0.8,"nutrients":[{"code":"ENERGY_KCAL","value":1},{"code":"ENERGY_KCAL","value":2}]}]}',
        '{"overall_confidence":0.8,"items":[{"name":"饭","weight_grams":"100","confidence":0.8,"nutrients":[{"code":"ENERGY_KCAL","value":1}]}]}',
        '{"status":"needs_review","reason_code":"OTHER","message":"复核"}',
        "```json\n{}\n```",
    ],
)
def test_contract_rejects_invalid_or_wrapped_results(payload):
    with pytest.raises((ValidationError, ValueError)):
        parse_meal_result(payload)


def test_agent_dispatch_surface_contains_only_readonly_mcp_tools():
    async def noop() -> str:
        return "{}"

    mcp_tools = [
        StructuredTool.from_function(coroutine=noop, name=name, description="authorized read")
        for name in ("capture_context", "nutrition_context")
    ]
    model = ScriptedMealModel(responses=[AIMessage(content="{}")])
    agent = build_meal_agent(model, mcp_tools, "test prompt")
    asyncio.run(agent.ainvoke({"messages": [{"role": "user", "content": "test"}]}))
    assert set(model.tool_bindings[0]) == {"capture_context", "nutrition_context"}


def test_prompt_uses_adjacent_maintained_skills():
    prompt = build_system_prompt()

    assert "diet-result-contract/SKILL.md" in prompt
    assert "meal-evidence-analysis/references/calculation.md" in prompt
    assert "不要自行请求 URL" in prompt
    assert "不得声称检索过知识库" in prompt
    assert "本次运行的最终优先规则" in prompt
    assert "weight_grams" in prompt
