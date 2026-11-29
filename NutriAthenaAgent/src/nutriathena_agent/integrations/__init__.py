"""External service adapters with lazy re-exports."""

from __future__ import annotations

from typing import Any

__all__ = [
    "AuthenticationError",
    "OAuthTokenError",
    "TokenVerifier",
    "fetch_client_credentials_token",
    "CapturedImage",
    "ImageInputError",
    "image_message_parts",
    "load_captured_images",
    "build_model",
    "build_meal_model",
]


def __getattr__(name: str) -> Any:
    if name in {
        "AuthenticationError",
        "OAuthTokenError",
        "TokenVerifier",
        "fetch_client_credentials_token",
    }:
        from . import auth

        return getattr(auth, name)
    if name in {
        "CapturedImage",
        "ImageInputError",
        "image_message_parts",
        "load_captured_images",
    }:
        from . import media

        return getattr(media, name)
    if name in {"build_model", "build_meal_model"}:
        from . import model

        return getattr(model, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
