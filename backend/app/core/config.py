"""Centralized typed application configuration loaded at startup."""

from __future__ import annotations

from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SYNC_PG_PREFIXES = (
    "postgres://",
    "postgresql://",
    "postgresql+psycopg://",
    "postgresql+psycopg2://",
)


def normalize_asyncpg_database_url(raw_url: str) -> str:
    """Normalize standard PostgreSQL URLs and `sslmode` query params for asyncpg."""
    normalized = raw_url.strip()
    for prefix in _SYNC_PG_PREFIXES:
        if normalized.startswith(prefix):
            normalized = "postgresql+asyncpg://" + normalized[len(prefix) :]
            break

    parts = urlsplit(normalized)
    if not parts.query:
        return normalized

    params = parse_qsl(parts.query, keep_blank_values=True)
    has_ssl = any(key == "ssl" for key, _ in params)
    has_sslmode = any(key == "sslmode" for key, _ in params)
    if not has_sslmode or has_ssl:
        return normalized

    rewritten_params = [("ssl" if key == "sslmode" else key, val) for key, val in params]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(rewritten_params), parts.fragment)
    )


class Settings(BaseSettings):
    """Application settings bound strictly to `APP_*` environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["development", "test", "production"] = "development"
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    timezone: str = "Asia/Ho_Chi_Minh"

    database_url: SecretStr
    database_pool_size: int = Field(default=10, ge=1)
    database_max_overflow: int = Field(default=5, ge=0)
    database_health_timeout_seconds: float = Field(default=3.0, gt=0)

    owner_id: UUID = UUID("00000000-0000-0000-0000-000000000001")
    owner_email: str = "owner@omnibrief.local"
    owner_password: SecretStr
    secret_key: SecretStr
    credential_encryption_key: SecretStr | None = None

    session_cookie_name: str = "omnibrief_session"
    session_ttl_seconds: int = Field(default=604800, ge=300)
    session_cookie_secure: bool | None = None
    dev_auto_login: bool = False

    news_freshness_hours: int = Field(default=72, ge=1, le=720)
    news_max_candidates_per_source: int = Field(default=20, ge=1, le=100)
    news_max_curations_per_run: int = Field(default=40, ge=1, le=200)
    news_sync_timeout_seconds: float = Field(default=600.0, gt=0, le=1800.0)
    news_simhash_max_distance: int = Field(default=3, ge=0, le=16)
    news_fetch_timeout_seconds: float = Field(default=15.0, gt=0, le=60)
    news_hn_min_points: int = Field(default=50, ge=0, le=10_000)
    news_hn_min_comments: int = Field(default=15, ge=0, le=10_000)
    news_hf_min_upvotes: int = Field(default=5, ge=0, le=10_000)
    news_github_min_stars: int = Field(default=0, ge=0, le=1_000_000)
    news_reddit_min_score: int = Field(default=50, ge=0, le=100_000)
    news_reddit_min_comments: int = Field(default=10, ge=0, le=100_000)
    news_x_min_likes: int = Field(default=25, ge=0, le=1_000_000)
    news_x_min_reposts: int = Field(default=5, ge=0, le=1_000_000)
    news_playwright_enabled: bool = True
    news_playwright_timeout_seconds: float = Field(default=25.0, gt=0, le=120.0)
    news_playwright_domain_concurrency: int = Field(default=1, ge=1, le=4)
    news_playwright_min_delay_seconds: float = Field(default=2.0, ge=0.0, le=30.0)
    news_sync_interval_minutes: int = Field(default=180, ge=1, le=10080)
    news_retention_days: int = Field(default=180, ge=1, le=3650)
    news_scheduler_enabled: bool = True

    email_sync_limit: int = Field(default=20, ge=1, le=2000)
    email_fetch_more_limit: int = Field(default=100, ge=1, le=2000)
    email_gmail_rate_per_min: int = Field(default=100, ge=1, le=1000)
    email_snippet_max_chars: int = Field(default=2000, ge=100, le=20000)
    email_sync_interval_minutes: int = Field(default=15, ge=1, le=10080)
    email_scheduler_enabled: bool = True
    email_drain_burst: int = Field(default=5, ge=1, le=2000)
    email_drain_interval_seconds: int = Field(default=310, ge=5, le=86400)
    email_drain_concurrency: int = Field(default=1, ge=1, le=16)

    jobs_scheduler_enabled: bool = True
    jobs_sync_interval_minutes: int = Field(default=360, ge=1, le=10080)
    jobs_max_age_days: int = Field(default=21, ge=1, le=365)
    jobs_dedup_window_days: int = Field(default=30, ge=1, le=365)
    jobs_fetch_timeout_seconds: float = Field(default=25.0, gt=0, le=120.0)
    jobs_sync_timeout_seconds: float = Field(default=600.0, gt=0, le=1800.0)
    jobs_results_per_board: int = Field(default=25, ge=1, le=100)
    jobs_proxies: str = ""
    jobs_playwright_vn_fallback: bool = True

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: object) -> object:
        if isinstance(value, str):
            return normalize_asyncpg_database_url(value)
        if isinstance(value, SecretStr):
            return SecretStr(normalize_asyncpg_database_url(value.get_secret_value()))
        return value

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {value}") from exc
        return value

    @field_validator("session_cookie_secure", "credential_encryption_key", mode="before")
    @classmethod
    def _empty_string_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @model_validator(mode="after")
    def validate_security_invariants(self) -> Settings:
        secret = self.secret_key.get_secret_value()
        if len(secret) < 16:
            raise ValueError("APP_SECRET_KEY must be at least 16 characters")
        if self.credential_encryption_key is not None:
            cred_secret = self.credential_encryption_key.get_secret_value()
            if len(cred_secret) < 16:
                raise ValueError("APP_CREDENTIAL_ENCRYPTION_KEY must be at least 16 characters")

        if self.env == "production":
            if self.dev_auto_login:
                raise ValueError("APP_DEV_AUTO_LOGIN cannot be enabled in production")
            if len(secret) < 32 or "replace-with" in secret:
                raise ValueError("APP_SECRET_KEY must be a strong secret in production")
            owner_password = self.owner_password.get_secret_value()
            if len(owner_password) < 12 or "change-me" in owner_password:
                raise ValueError(
                    "APP_OWNER_PASSWORD must be changed from placeholder in production"
                )
        return self

    @property
    def effective_cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.env == "production"

    @property
    def effective_credential_secret(self) -> str:
        if self.credential_encryption_key is not None:
            return self.credential_encryption_key.get_secret_value()
        return self.secret_key.get_secret_value()

    @property
    def parsed_cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def parsed_jobs_proxies(self) -> list[str]:
        return [proxy.strip() for proxy in self.jobs_proxies.split(",") if proxy.strip()]


class LlmSettings(BaseSettings):
    """OpenAI-compatible LLM provider settings bound to `LLM_*` variables."""

    model_config = SettingsConfigDict(
        env_prefix="LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    base_url: str = "https://api.groq.com/openai/v1"
    api_key: SecretStr | None = None
    model: str = "llama-3.3-70b-versatile"
    timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=5)
    long_summary_min_score: int = Field(default=7, ge=1, le=10)
    max_concurrency: int = Field(default=4, ge=1, le=16)

    @field_validator("api_key", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


class EmbeddingSettings(BaseSettings):
    """OpenAI-compatible embedding provider settings bound to `EMBEDDING_*` variables."""

    model_config = SettingsConfigDict(
        env_prefix="EMBEDDING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    api_key: SecretStr | None = None
    model: str = "gemini-embedding-001"
    dimensions: int = Field(default=768, ge=1, le=4096)
    timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=5)
    max_concurrency: int = Field(default=4, ge=1, le=16)

    @field_validator("api_key", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


class GmailOAuthSettings(BaseSettings):
    """Gmail read-only OAuth 2.0 client settings bound to `GMAIL_OAUTH_*` variables."""

    model_config = SettingsConfigDict(
        env_prefix="GMAIL_OAUTH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    client_id: str | None = None
    client_secret: SecretStr | None = None
    redirect_uri: str = "http://localhost:8000/api/v1/email/oauth/callback"
    frontend_redirect_url: str = "http://localhost:5173/?tab=emails"
    auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    token_url: str = "https://oauth2.googleapis.com/token"
    revoke_url: str = "https://oauth2.googleapis.com/revoke"
    userinfo_url: str = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
    timeout_seconds: float = Field(default=15.0, gt=0, le=60)

    @field_validator("client_id", "client_secret", mode="before")
    @classmethod
    def _empty_string_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @property
    def is_configured(self) -> bool:
        """Return True when both OAuth client ID and client secret are present."""
        return bool(self.client_id and self.client_secret is not None)


class JevSettings(BaseSettings):
    """TypeSafe Jev `/v1/systemone` classifier settings bound to `JEV_*` variables."""

    model_config = SettingsConfigDict(
        env_prefix="JEV_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    base_url: str = "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
    api_key: SecretStr | None = None
    model: str = "typesafe-ai/jev"
    timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=5)

    @field_validator("api_key", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


class EmailSettings(BaseSettings):
    """Email triage provider preferences bound to `EMAIL_*` variables."""

    model_config = SettingsConfigDict(
        env_prefix="EMAIL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    classifier_provider: Literal["auto", "jev", "llm"] = "auto"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    max_body_chars_for_triage: int = Field(default=4000, ge=200, le=20000)
