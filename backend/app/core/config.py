"""Environment-based application configuration.

The only secret held here is the optional Groq key, stored as ``SecretStr`` and
excluded from ``repr``/serialization. No endpoint returns ``Settings``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

load_dotenv()

_ENV_PREFIX = "MINDVAULT_"
_DEFAULT_CORS_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

# backend/app/core/config.py -> backend/app/core -> app -> backend -> repository root.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATABASE_URL = "sqlite:///./storage/mindvault.db"
# Kept for backward-compatible settings/env parsing; vector search now uses the
# SQL database (pgvector on PostgreSQL) instead of a local Chroma directory.
DEFAULT_CHROMA_PATH = "./storage/chroma"
DEFAULT_CHROMA_COLLECTION = "mindvault_chunks"
DEFAULT_RETRIEVAL_TOP_K = 8

# Verified against Groq's official supported-models list on 2026-11-20:
# openai/gpt-oss-20b is listed as a production model. Override with
# MINDVAULT_LLM_MODEL if the account or Groq's catalogue changes.
LLM_PROVIDER_GROQ = "groq"
DEFAULT_LLM_MODEL = "openai/gpt-oss-20b"
DEFAULT_LLM_TIMEOUT_SECONDS = 30.0
DEFAULT_LLM_CONTEXT_MAX_CHARS = 12_000

DEFAULT_AUTH_COOKIE_NAME = "mindvault_session"
DEFAULT_AUTH_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
DEFAULT_AUTH_COOKIE_SAMESITE = "lax"
VALID_AUTH_SAMESITE = frozenset({"lax", "strict", "none"})


def _resolve_path(value: str | Path) -> Path:
    """Anchor a relative filesystem path to the repository root.

    This mirrors :func:`_resolve_sqlite_url`: Uvicorn may be launched from
    either ``backend/`` or the repository root, and both must resolve to the
    same on-disk location. Absolute paths are left untouched.
    """

    path = Path(value)
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _normalize_database_url(value: str) -> str:
    """Normalize supported database URLs without mangling secrets.

    - Relative SQLite paths are anchored to the repository root.
    - PostgreSQL URLs are normalized to the installed psycopg v3 driver when
      no explicit driver is supplied (``postgres://``/``postgresql://``).
    - Other URLs are returned unchanged.
    """

    raw = value.strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()

    if scheme.startswith("sqlite"):
        return _resolve_sqlite_url(raw)

    if scheme in {"postgres", "postgresql"}:
        return "postgresql+psycopg://" + raw.split("://", 1)[1]
    if scheme == "postgresql+psycopg":
        return raw
    if scheme.startswith("postgresql+"):
        return raw
    return raw


def _resolve_sqlite_url(value: str) -> str:
    """Anchor relative SQLite paths to the repository root.

    Uvicorn may be launched from ``backend/`` or the repository root. Without
    this, ``sqlite:///./storage/mindvault.db`` would point at two different
    files. Absolute paths and special in-memory URLs are left untouched.
    """

    parts = urlsplit(value)
    if not parts.scheme.startswith("sqlite") or parts.netloc or not parts.path.startswith("/"):
        return value

    candidate = parts.path[1:]
    if candidate in {":memory:", ""} or candidate.startswith("file:"):
        return value

    path = Path(candidate)
    if path.is_absolute():
        return value

    resolved = (PROJECT_ROOT / path).resolve()
    url = f"{parts.scheme}:///{resolved.as_posix()}"
    if parts.query:
        url += f"?{parts.query}"
    if parts.fragment:
        url += f"#{parts.fragment}"
    return url


class Settings(BaseModel):
    """Validated, environment-driven settings for the application."""

    application: str = "MindVault"
    version: str = "1.0.0"
    environment: str = "development"
    log_level: str = Field(default="INFO")
    cors_origins: tuple[str, ...] = Field(default=_DEFAULT_CORS_ORIGINS)
    docs_enabled: bool = True
    api_title: str = "MindVault API"
    api_description: str = "Foundation API for the MindVault knowledge application."
    database_url: str = Field(default=DEFAULT_DATABASE_URL, validate_default=True)
    fetch_timeout_seconds: float = Field(default=10.0, gt=0)
    fetch_max_bytes: int = Field(default=2_000_000, gt=0)
    fetch_max_redirects: int = Field(default=3, ge=0)
    # Total encoded-token budget, special tokens included. 256 matches the
    # installed MiniLM-L6-v2 model's max_seq_length.
    chunk_size_tokens: int = Field(default=256, gt=0)
    chunk_overlap_tokens: int = Field(default=60, ge=0)
    chroma_path: Path = Field(default=Path(DEFAULT_CHROMA_PATH), validate_default=True)
    chroma_collection_name: str = Field(default=DEFAULT_CHROMA_COLLECTION, min_length=1)
    retrieval_top_k: int = Field(default=DEFAULT_RETRIEVAL_TOP_K, gt=0)
    llm_provider: str = Field(default=LLM_PROVIDER_GROQ, min_length=1)
    groq_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, min_length=1)
    llm_timeout_seconds: float = Field(default=DEFAULT_LLM_TIMEOUT_SECONDS, gt=0)
    llm_context_max_chars: int = Field(default=DEFAULT_LLM_CONTEXT_MAX_CHARS, gt=0)
    # Authentication. Secure cookies require HTTPS; SameSite=None additionally
    # requires Secure and explicit CSRF protection (both enforced below).
    auth_cookie_name: str = Field(default=DEFAULT_AUTH_COOKIE_NAME, min_length=1)
    auth_cookie_secure: bool = False
    auth_cookie_samesite: str = DEFAULT_AUTH_COOKIE_SAMESITE
    auth_cookie_domain: str | None = None
    auth_session_ttl_seconds: int = Field(
        default=DEFAULT_AUTH_SESSION_TTL_SECONDS,
        gt=0,
    )
    auth_csrf_protection: bool = False

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(origin.strip() for origin in value.split(",") if origin.strip())
        return value

    @field_validator("cors_origins")
    @classmethod
    def _reject_wildcard_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        # Credentialed CORS must never echo an arbitrary origin.
        if "*" in value:
            raise ValueError(
                "cors_origins must contain explicit origins because credentialed "
                "requests are enabled"
            )
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().upper()
            if normalized not in _VALID_LOG_LEVELS:
                raise ValueError(f"log_level must be one of {sorted(_VALID_LOG_LEVELS)}")
            return normalized
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url_value(cls, value: object) -> object:
        if isinstance(value, str):
            return _normalize_database_url(value)
        return value

    @field_validator("chroma_path", mode="before")
    @classmethod
    def _normalize_chroma_path(cls, value: object) -> object:
        if isinstance(value, (str, Path)):
            return _resolve_path(value)
        return value

    @field_validator("llm_provider", "llm_model", mode="before")
    @classmethod
    def _normalize_llm_text(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("llm_provider", mode="after")
    @classmethod
    def _normalize_llm_provider(cls, value: str) -> str:
        return value.lower()

    @field_validator("auth_cookie_name", mode="before")
    @classmethod
    def _normalize_cookie_name(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("auth_cookie_samesite", mode="before")
    @classmethod
    def _normalize_samesite(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized not in VALID_AUTH_SAMESITE:
                raise ValueError(
                    f"auth_cookie_samesite must be one of {sorted(VALID_AUTH_SAMESITE)}"
                )
            return normalized
        return value

    @field_validator("auth_cookie_domain", mode="before")
    @classmethod
    def _normalize_cookie_domain(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def _validate_chunk_settings(self) -> Settings:
        # An overlap equal to (or larger than) the chunk size would never
        # advance the chunking window, so reject it at the config boundary.
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("chunk_overlap_tokens must be smaller than chunk_size_tokens")
        return self

    @model_validator(mode="after")
    def _validate_auth_settings(self) -> Settings:
        if self.auth_cookie_samesite == "none" and not self.auth_cookie_secure:
            raise ValueError("SameSite=None cookies require auth_cookie_secure=true")
        if self.auth_cookie_samesite == "none" and not self.auth_csrf_protection:
            raise ValueError(
                "SameSite=None cookies require auth_csrf_protection=true; do not rely "
                "on SameSite alone for cross-site deployments"
            )
        if self.environment.strip().lower() == "production" and not self.auth_cookie_secure:
            raise ValueError("production deployments require auth_cookie_secure=true")
        return self

    @classmethod
    def from_env(cls) -> Settings:
        """Build settings from ``MINDVAULT_*`` environment variables."""

        def env(name: str, default: str) -> str:
            return os.getenv(f"{_ENV_PREFIX}{name}", default)

        return cls(
            application=env("APPLICATION", "MindVault"),
            version=env("VERSION", "1.0.0"),
            environment=env("ENVIRONMENT", "development"),
            log_level=env("LOG_LEVEL", "INFO"),
            cors_origins=env("CORS_ORIGINS", ",".join(_DEFAULT_CORS_ORIGINS)),
            docs_enabled=env("DOCS_ENABLED", "true").strip().lower() in _TRUE_VALUES,
            database_url=env("DATABASE_URL", DEFAULT_DATABASE_URL),
            fetch_timeout_seconds=float(env("FETCH_TIMEOUT_SECONDS", "10.0")),
            fetch_max_bytes=int(env("FETCH_MAX_BYTES", "2000000")),
            fetch_max_redirects=int(env("FETCH_MAX_REDIRECTS", "3")),
            chunk_size_tokens=int(env("CHUNK_SIZE_TOKENS", "256")),
            chunk_overlap_tokens=int(env("CHUNK_OVERLAP_TOKENS", "60")),
            chroma_path=env("CHROMA_PATH", DEFAULT_CHROMA_PATH),
            chroma_collection_name=env("CHROMA_COLLECTION", DEFAULT_CHROMA_COLLECTION),
            retrieval_top_k=int(env("RETRIEVAL_TOP_K", str(DEFAULT_RETRIEVAL_TOP_K))),
            llm_provider=env("LLM_PROVIDER", LLM_PROVIDER_GROQ),
            groq_api_key=env("GROQ_API_KEY", "") or None,
            llm_model=env("LLM_MODEL", DEFAULT_LLM_MODEL),
            llm_timeout_seconds=float(
                env("LLM_TIMEOUT", str(DEFAULT_LLM_TIMEOUT_SECONDS))
            ),
            llm_context_max_chars=int(
                env("LLM_CONTEXT_MAX_CHARS", str(DEFAULT_LLM_CONTEXT_MAX_CHARS))
            ),
            auth_cookie_name=env("AUTH_COOKIE_NAME", DEFAULT_AUTH_COOKIE_NAME),
            auth_cookie_secure=env("AUTH_COOKIE_SECURE", "false").strip().lower()
            in _TRUE_VALUES,
            auth_cookie_samesite=env(
                "AUTH_COOKIE_SAMESITE", DEFAULT_AUTH_COOKIE_SAMESITE
            ),
            auth_cookie_domain=env("AUTH_COOKIE_DOMAIN", "") or None,
            auth_session_ttl_seconds=int(
                env("AUTH_SESSION_TTL_SECONDS", str(DEFAULT_AUTH_SESSION_TTL_SECONDS))
            ),
            auth_csrf_protection=env("AUTH_CSRF_PROTECTION", "false").strip().lower()
            in _TRUE_VALUES,
        )


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""

    return Settings.from_env()
