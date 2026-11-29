"""Service JWT verification and OAuth client-credentials token exchange."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient

from ..config import RuntimeSettings

_ALGORITHMS = ("RS256", "RS384", "ES256", "ES384")


class AuthenticationError(RuntimeError):
    """Bearer service token is missing, malformed, expired, or unauthorized."""


class OAuthTokenError(RuntimeError):
    """Client-credentials token exchange failed."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TokenVerifier:
    """Verify HealthMind-to-Agent JWT bearer tokens against configured JWKS."""

    def __init__(
        self, settings: RuntimeSettings, jwks_client: Any | None = None
    ) -> None:
        self.settings = settings
        self.jwks_client = jwks_client or PyJWKClient(
            settings.oauth_jwks_url,
            cache_keys=True,
            cache_jwk_set=True,
            timeout=5,
        )

    async def verify(self, token: str) -> dict[str, Any]:
        try:
            signing_key = await asyncio.to_thread(
                self.jwks_client.get_signing_key_from_jwt, token
            )
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=list(_ALGORITHMS),
                audience=self.settings.oauth_audience,
                issuer=self.settings.oauth_issuer,
                options={"require": ["exp", "iss", "aud"]},
            )
        except Exception as exception:
            raise AuthenticationError("Invalid service access token") from exception

        caller = claims.get("azp") or claims.get("client_id")
        if caller != self.settings.oauth_client_id:
            raise AuthenticationError("Invalid service access token")
        if self.settings.oauth_scope not in _extract_scopes(claims):
            raise AuthenticationError("Invalid service access token")
        return claims


def _extract_scopes(claims: dict[str, Any]) -> set[str]:
    raw = claims.get("scope", claims.get("scp", ""))
    if isinstance(raw, str):
        return set(raw.split())
    if isinstance(raw, list):
        return {str(scope) for scope in raw}
    return set()


async def fetch_client_credentials_token(
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    scope: str,
    timeout: float = 15.0,
    client: httpx.AsyncClient | None = None,
) -> tuple[str, int]:
    """Request an OAuth client_credentials access token without following redirects.

    Returns ``(access_token, http_status_code)``.
    """
    form = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
        "scope": scope,
    }
    own_client = client is None
    session = client or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        try:
            response = await session.post(token_url, data=form, follow_redirects=False)
        except httpx.HTTPError as exception:
            raise OAuthTokenError(
                "OAuth token endpoint could not be reached"
            ) from exception
    finally:
        if own_client:
            await session.aclose()

    if not response.is_success:
        error = OAuthTokenError(
            f"OAuth token request failed with HTTP {response.status_code}",
            status_code=response.status_code,
        )
        try:
            payload = response.json()
        except (ValueError, AttributeError):
            payload = {}
        if isinstance(payload, dict):
            for key in ("error", "error_description"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    error.add_note(f"oauth_{key}={value[:200]}")
        raise error

    try:
        body = response.json()
        access_token = body.get("access_token") if isinstance(body, dict) else None
    except (ValueError, AttributeError) as exception:
        raise OAuthTokenError(
            "OAuth token endpoint returned invalid JSON",
            status_code=response.status_code,
        ) from exception
    if not isinstance(body, dict):
        raise OAuthTokenError(
            "OAuth token endpoint returned invalid JSON",
            status_code=response.status_code,
        )
    if not isinstance(access_token, str) or not access_token:
        raise OAuthTokenError(
            "OAuth token response did not contain access_token",
            status_code=response.status_code,
        )
    return access_token, response.status_code
