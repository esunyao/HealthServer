"""Meal analysis package with lazy re-exports so contract/prompt imports stay fast."""

from __future__ import annotations

from typing import Any

__all__ = [
    "REQUIRED_CONTEXT_TOOLS",
    "build_meal_agent",
    "FoodItem",
    "MealAnalysis",
    "MealResult",
    "NeedsReview",
    "Nutrient",
    "parse_meal_result",
    "result_dict",
    "validate_meal_result",
    "build_meal_request_text",
    "build_meal_user_message",
    "extract_final_text",
    "build_system_prompt",
    "default_skill_root",
    "LangChainMealRunner",
    "run_meal_analysis",
]


def __getattr__(name: str) -> Any:
    if name in {"REQUIRED_CONTEXT_TOOLS", "build_meal_agent"}:
        from . import agent

        return getattr(agent, name)
    if name in {
        "FoodItem",
        "MealAnalysis",
        "MealResult",
        "NeedsReview",
        "Nutrient",
        "parse_meal_result",
        "result_dict",
        "validate_meal_result",
    }:
        from . import contract

        return getattr(contract, name)
    if name in {"build_meal_request_text", "build_meal_user_message", "extract_final_text"}:
        from . import input as meal_input

        return getattr(meal_input, name)
    if name in {"build_system_prompt", "default_skill_root"}:
        from . import prompt

        return getattr(prompt, name)
    if name in {"LangChainMealRunner", "run_meal_analysis"}:
        from . import runner

        return getattr(runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
