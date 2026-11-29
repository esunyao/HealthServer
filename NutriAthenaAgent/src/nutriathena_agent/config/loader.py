"""Pure configuration resolution (overrides > env > .env > config.yaml) without mutating os.environ."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, TypeVar
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..observability.levels import (
    DEBUG_ENV,
    LOG_COLOR_ENV,
    LOG_FILE_ENV,
    LOG_FORMAT_ENV,
    LOG_LEVEL_ENV,
    DebugLevel,
    LogFormat,
    parse_debug_level,
    parse_log_format,
    parse_log_level,
)
from ..runtime.paths import MODULE_ROOT
from .models import (
    DEFAULT_MCP_SCOPES,
    DEFAULT_MODEL,
    LoggingSettings,
    MealSettings,
    MigrationSettings,
    ModelSettings,
    RuntimeSettings,
    SmokeSettings,
)

API_KEY_VAR = "NUTRIATHENA_MODEL_API_KEY"
BASE_URL_VAR = "NUTRIATHENA_MODEL_BASE_URL"
MODEL_VAR = "NUTRIATHENA_MODEL_ID"
MEAL_MODEL_VAR = "NUTRIATHENA_MEAL_MODEL_ID"
CONFIG_FILE = MODULE_ROOT / "config.yaml"
ENV_FILE = MODULE_ROOT / ".env"
_PREFIX = "NUTRIATHENA_"

_T = TypeVar("_T", bound=BaseModel)


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key.startswith(_PREFIX) or not key.isidentifier():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            values[key] = value
    return values


def _flatten_yaml(node: dict[str, Any], prefix: str):
    for key, value in node.items():
        if not isinstance(key, str) or not key.isidentifier():
            raise RuntimeError("config.yaml 的键必须由字母、数字或下划线组成")
        name = prefix + key.upper()
        if isinstance(value, dict):
            yield from _flatten_yaml(value, name + "_")
        elif isinstance(value, list):
            yield name, ",".join(map(str, value))
        elif value is not None:
            yield name, str(value)


def _read_yaml(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeError) as exception:
        mark = getattr(exception, "problem_mark", None)
        where = f"第 {mark.line + 1} 行" if mark is not None else "未知位置"
        raise RuntimeError(f"config.yaml 格式错误（{where}）") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise RuntimeError("config.yaml 顶层必须是键值映射")
    return {name: value for name, value in _flatten_yaml(data, _PREFIX) if value}


def resolve_config_env(
    environ: Mapping[str, str] | None = None,
    *,
    overrides: Mapping[str, str | None] | None = None,
    env_file: Path | None = None,
    config_file: Path | None = None,
) -> dict[str, str]:
    """Resolve effective NUTRIATHENA_* keys cleanly without mutating os.environ.

    Precedence: explicit overrides > process environment > .env > config.yaml.
    Empty strings and nulls do not override lower-priority values.
    """
    process_env = os.environ if environ is None else environ
    merged: dict[str, str] = {}
    if process_env.get("NUTRIATHENA_SKIP_LOCAL_CONFIG") != "1":
        merged.update(_read_yaml(config_file or CONFIG_FILE))
        merged.update(_read_dotenv(env_file or ENV_FILE))
    for name, value in process_env.items():
        if name.startswith(_PREFIX) and value:
            merged[name] = value
    if overrides:
        for name, value in overrides.items():
            if value is not None and value != "":
                merged[name] = value
    return merged


def _strict_int(value: Any) -> Any:
    """Reject float strings like '8101.0' when parsing integer environment values."""
    return int(value) if isinstance(value, str) else value


def _strip_str(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _split_hosts(value: Any) -> Any:
    if isinstance(value, str):
        return frozenset(item.strip().lower() for item in value.split(",") if item.strip())
    return value


class _EnvSchema(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)


class _LoggingSchema(_EnvSchema):
    level: str = Field(default="INFO", alias=LOG_LEVEL_ENV)
    format: LogFormat = Field(default=LogFormat.TEXT, alias=LOG_FORMAT_ENV)
    color: str = Field(default="auto", alias=LOG_COLOR_ENV)
    file: str | None = Field(default=None, alias=LOG_FILE_ENV)
    debug_level: DebugLevel = Field(default=DebugLevel.OFF, alias=DEBUG_ENV)

    @field_validator("level", mode="before")
    @classmethod
    def _validate_level(cls, value: Any) -> str:
        return parse_log_level(value)

    @field_validator("format", mode="before")
    @classmethod
    def _validate_format(cls, value: Any) -> LogFormat:
        return parse_log_format(value)

    @field_validator("color", mode="before")
    @classmethod
    def _validate_color(cls, value: Any) -> str:
        return str(value or "auto").strip()

    @field_validator("file", mode="before")
    @classmethod
    def _validate_file(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("debug_level", mode="before")
    @classmethod
    def _validate_debug(cls, value: Any) -> DebugLevel:
        return parse_debug_level(value)


class _MigrationSchema(_EnvSchema):
    database_url: str = Field(min_length=1, repr=False, alias="NUTRIATHENA_DATABASE_URL")

    @field_validator("database_url", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return _strip_str(value)


class _ModelSchema(_EnvSchema):
    model: str = Field(default=DEFAULT_MODEL, min_length=1, alias=MODEL_VAR)
    api_key: str = Field(min_length=1, repr=False, alias=API_KEY_VAR)
    base_url: str = Field(min_length=1, alias=BASE_URL_VAR)


class _MealSchema(_ModelSchema):
    model: str = Field(min_length=1, alias=MEAL_MODEL_VAR)
    mcp_url: str = Field(min_length=1, alias="NUTRIATHENA_MCP_URL")
    token_url: str = Field(min_length=1, alias="NUTRIATHENA_MCP_OAUTH_TOKEN_URL")
    oauth_client_id: str = Field(min_length=1, alias="NUTRIATHENA_MCP_CLIENT_ID")
    oauth_client_secret: str = Field(
        min_length=1, repr=False, alias="NUTRIATHENA_MCP_CLIENT_SECRET"
    )
    mcp_scopes: str = Field(default=DEFAULT_MCP_SCOPES, alias="NUTRIATHENA_MCP_SCOPES")
    media_allowed_hosts: Annotated[frozenset[str], Field(alias="NUTRIATHENA_MEDIA_ALLOWED_HOSTS")] = (
        frozenset()
    )
    debug_level: DebugLevel = Field(default=DebugLevel.OFF, alias=DEBUG_ENV)

    @field_validator("media_allowed_hosts", mode="before")
    @classmethod
    def _parse_hosts(cls, value: Any) -> Any:
        return _split_hosts(value)

    @field_validator("debug_level", mode="before")
    @classmethod
    def _parse_debug(cls, value: Any) -> DebugLevel:
        return parse_debug_level(value)


class _RuntimeSchema(_EnvSchema):
    host: str = Field(default="0.0.0.0", alias="NUTRIATHENA_HOST")
    port: int = Field(default=8101, ge=1, le=65535, alias="NUTRIATHENA_PORT")
    database_url: str = Field(min_length=1, repr=False, alias="NUTRIATHENA_DATABASE_URL")
    oauth_issuer: str = Field(min_length=1, alias="NUTRIATHENA_OAUTH_ISSUER")
    oauth_jwks_url: str = Field(min_length=1, alias="NUTRIATHENA_OAUTH_JWKS_URL")
    oauth_audience: str = Field(default="healthmind-agent", alias="NUTRIATHENA_OAUTH_AUDIENCE")
    oauth_client_id: str = Field(default="healthmind-agent", alias="NUTRIATHENA_OAUTH_CLIENT_ID")
    oauth_scope: str = Field(default="healthmind.agent.run", alias="NUTRIATHENA_OAUTH_SCOPE")
    release_id: UUID = Field(alias="NUTRIATHENA_RELEASE_ID")
    deployment_key: str = Field(min_length=1, alias="NUTRIATHENA_DEPLOYMENT_KEY")
    assistant_id: str = Field(min_length=1, alias="NUTRIATHENA_ASSISTANT_ID")
    worker_poll_seconds: float = Field(
        default=0.5, ge=0.05, le=30, allow_inf_nan=False, alias="NUTRIATHENA_WORKER_POLL_SECONDS"
    )
    lease_seconds: int = Field(default=90, ge=10, le=3600, alias="NUTRIATHENA_LEASE_SECONDS")
    run_timeout_seconds: int = Field(
        default=600, ge=5, le=7200, alias="NUTRIATHENA_RUN_TIMEOUT_SECONDS"
    )
    result_retention_hours: int = Field(
        default=24, ge=24, le=720, alias="NUTRIATHENA_RESULT_RETENTION_HOURS"
    )
    row_retention_days: int = Field(
        default=180, ge=180, le=3650, alias="NUTRIATHENA_ROW_RETENTION_DAYS"
    )
    debug_level: DebugLevel = Field(default=DebugLevel.OFF, alias=DEBUG_ENV)

    @field_validator(
        "port",
        "lease_seconds",
        "run_timeout_seconds",
        "result_retention_hours",
        "row_retention_days",
        mode="before",
    )
    @classmethod
    def _parse_int(cls, value: Any) -> Any:
        return _strict_int(value)

    @field_validator(
        "database_url",
        "oauth_issuer",
        "oauth_jwks_url",
        "release_id",
        "deployment_key",
        "assistant_id",
        mode="before",
    )
    @classmethod
    def _strip_required(cls, value: Any) -> Any:
        return _strip_str(value)

    @field_validator("debug_level", mode="before")
    @classmethod
    def _parse_debug(cls, value: Any) -> DebugLevel:
        return parse_debug_level(value)


class _SmokeSchema(_EnvSchema):
    base_url: str = Field(min_length=1, alias="NUTRIATHENA_SMOKE_BASE_URL")
    token_url: str = Field(min_length=1, alias="NUTRIATHENA_SMOKE_TOKEN_URL")
    client_id: str = Field(min_length=1, alias="NUTRIATHENA_SMOKE_CLIENT_ID")
    client_secret: str = Field(
        min_length=1, repr=False, alias="NUTRIATHENA_SMOKE_CLIENT_SECRET"
    )
    scope: str = Field(min_length=1, alias="NUTRIATHENA_SMOKE_SCOPE")
    timeout_seconds: int = Field(
        default=660, ge=1, le=7200, alias="NUTRIATHENA_SMOKE_TIMEOUT_SECONDS"
    )

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def _parse_int(cls, value: Any) -> Any:
        return _strict_int(value)

    @field_validator("base_url", "token_url", "client_id", "scope", mode="before")
    @classmethod
    def _strip_values(cls, value: Any) -> Any:
        return _strip_str(value)


def _validate(
    schema: type[_EnvSchema],
    target: type[_T],
    *,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, str | None] | None = None,
    defaults: Mapping[str, str] | None = None,
) -> _T:
    raw = resolve_config_env(environ, overrides=overrides)
    if defaults:
        for key, value in defaults.items():
            raw.setdefault(key, value)
    try:
        parsed = schema.model_validate(raw)
        return target.model_validate(parsed.model_dump())
    except ValidationError as exception:
        # Never put input values (especially credentials) into config errors.
        names = "、".join(
            ".".join(map(str, item["loc"]))
            for item in exception.errors(include_input=False)
        )
        raise RuntimeError(f"运行配置无效或缺失：{names}") from exception


def _debug_overrides(debug_override: DebugLevel | str | None) -> dict[str, str] | None:
    if debug_override is None:
        return None
    value = debug_override.value if isinstance(debug_override, DebugLevel) else str(debug_override)
    return {DEBUG_ENV: value}


def load_logging_settings(
    *,
    debug_override: DebugLevel | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> LoggingSettings:
    return _validate(
        _LoggingSchema,
        LoggingSettings,
        environ=environ,
        overrides=_debug_overrides(debug_override),
    )


def load_migration_settings(
    *,
    environ: Mapping[str, str] | None = None,
) -> MigrationSettings:
    return _validate(_MigrationSchema, MigrationSettings, environ=environ)


def load_model_settings(
    *,
    environ: Mapping[str, str] | None = None,
) -> ModelSettings:
    return _validate(_ModelSchema, ModelSettings, environ=environ)


def load_meal_settings(
    *,
    debug_override: DebugLevel | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> MealSettings:
    return _validate(
        _MealSchema,
        MealSettings,
        environ=environ,
        overrides=_debug_overrides(debug_override),
    )


def load_runtime_settings(
    *,
    debug_override: DebugLevel | str | None = None,
    environ: Mapping[str, str] | None = None,
) -> RuntimeSettings:
    return _validate(
        _RuntimeSchema,
        RuntimeSettings,
        environ=environ,
        overrides=_debug_overrides(debug_override),
    )


def load_smoke_settings(
    runtime_settings: RuntimeSettings | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> SmokeSettings:
    defaults: dict[str, str] = {}
    if runtime_settings is not None:
        defaults["NUTRIATHENA_SMOKE_BASE_URL"] = f"http://127.0.0.1:{runtime_settings.port}"
        defaults["NUTRIATHENA_SMOKE_SCOPE"] = runtime_settings.oauth_scope
    settings = _validate(
        _SmokeSchema,
        SmokeSettings,
        environ=environ,
        defaults=defaults,
    )
    return settings.model_copy(update={"base_url": settings.base_url.rstrip("/")})
