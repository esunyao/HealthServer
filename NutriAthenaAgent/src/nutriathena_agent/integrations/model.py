"""Assemble configured ChatOpenAI clients without owning configuration loading."""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from ..config import MealSettings, ModelSettings


def build_model(settings: ModelSettings | None = None) -> ChatOpenAI:
    """Build the teaching chat model, loading settings lazily only when omitted."""
    if settings is None:
        from ..config import load_model_settings

        settings = load_model_settings()
    return ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        api_key=settings.api_key,
    )


def build_meal_model(settings: MealSettings) -> ChatOpenAI:
    """Build the configured vision model with bounded retries and timeout."""
    return ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        api_key=settings.api_key,
        temperature=0,
        timeout=180,
        max_retries=1,
    )
