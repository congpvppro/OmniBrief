"""Typed runtime settings for the separated Phase 4 `agent` package."""

from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    """Typed settings bound to `.env` for LLM, embeddings, LangSmith, RAG, and privacy gates."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    llm_base_url: str = Field(
        default="https://api.groq.com/openai/v1",
        validation_alias=AliasChoices("LLM_BASE_URL", "llm_base_url"),
    )
    llm_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("LLM_API_KEY", "llm_api_key"),
    )
    llm_model: str = Field(
        default="openai/gpt-oss-120b",
        validation_alias=AliasChoices("LLM_MODEL", "llm_model"),
    )
    llm_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=120,
        validation_alias=AliasChoices("LLM_TIMEOUT_SECONDS", "llm_timeout_seconds"),
    )
    llm_max_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        validation_alias=AliasChoices("LLM_MAX_RETRIES", "llm_max_retries"),
    )

    embedding_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai/",
        validation_alias=AliasChoices("EMBEDDING_BASE_URL", "embedding_base_url"),
    )
    embedding_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EMBEDDING_API_KEY", "embedding_api_key"),
    )
    embedding_model: str = Field(
        default="gemini-embedding-001",
        validation_alias=AliasChoices("EMBEDDING_MODEL", "embedding_model"),
    )
    embedding_dimensions: int = Field(
        default=768,
        ge=1,
        le=4096,
        validation_alias=AliasChoices("EMBEDDING_DIMENSIONS", "embedding_dimensions"),
    )
    embedding_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=120,
        validation_alias=AliasChoices("EMBEDDING_TIMEOUT_SECONDS", "embedding_timeout_seconds"),
    )
    embedding_max_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        validation_alias=AliasChoices("EMBEDDING_MAX_RETRIES", "embedding_max_retries"),
    )

    langsmith_tracing: bool = Field(
        default=False,
        validation_alias=AliasChoices("LANGSMITH_TRACING", "langsmith_tracing"),
    )
    langsmith_endpoint: str = Field(
        default="https://api.smith.langchain.com",
        validation_alias=AliasChoices("LANGSMITH_ENDPOINT", "langsmith_endpoint"),
    )
    langsmith_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("LANGSMITH_API_KEY", "langsmith_api_key"),
    )
    langsmith_project: str = Field(
        default="omnibrief-agent",
        validation_alias=AliasChoices("LANGSMITH_PROJECT", "langsmith_project"),
    )

    tavily_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("TAVILY_API_KEY", "tavily_api_key"),
    )

    allow_cloud_for_email: bool = Field(
        default=False,
        validation_alias=AliasChoices("AGENT_ALLOW_CLOUD_FOR_EMAIL", "allow_cloud_for_email"),
    )
    allow_cloud_for_cv: bool = Field(
        default=False,
        validation_alias=AliasChoices("AGENT_ALLOW_CLOUD_FOR_CV", "allow_cloud_for_cv"),
    )

    chunk_size: int = Field(
        default=512,
        ge=64,
        le=4096,
        validation_alias=AliasChoices("AGENT_CHUNK_SIZE", "chunk_size"),
    )
    chunk_overlap: int = Field(
        default=64,
        ge=0,
        le=512,
        validation_alias=AliasChoices("AGENT_CHUNK_OVERLAP", "chunk_overlap"),
    )
    max_rag_top_k: int = Field(
        default=12,
        ge=1,
        le=50,
        validation_alias=AliasChoices("AGENT_MAX_RAG_TOP_K", "max_rag_top_k"),
    )
    embedding_version_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("AGENT_EMBEDDING_VERSION", "embedding_version_override"),
    )

    eval_llm_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_LLM_BASE_URL", "eval_llm_base_url"),
    )
    eval_llm_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_LLM_API_KEY", "eval_llm_api_key"),
    )
    eval_llm_model: str | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_LLM_MODEL", "eval_llm_model"),
    )
    eval_embedding_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_EMBEDDING_BASE_URL", "eval_embedding_base_url"),
    )
    eval_embedding_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_EMBEDDING_API_KEY", "eval_embedding_api_key"),
    )
    eval_embedding_model: str | None = Field(
        default=None,
        validation_alias=AliasChoices("EVAL_EMBEDDING_MODEL", "eval_embedding_model"),
    )
    eval_max_workers: int = Field(
        default=2,
        ge=1,
        le=16,
        validation_alias=AliasChoices("EVAL_MAX_WORKERS", "eval_max_workers"),
    )
    eval_max_retries: int = Field(
        default=4,
        ge=0,
        le=10,
        validation_alias=AliasChoices("EVAL_MAX_RETRIES", "eval_max_retries"),
    )

    @field_validator(
        "llm_api_key",
        "embedding_api_key",
        "langsmith_api_key",
        "tavily_api_key",
        "embedding_version_override",
        "eval_llm_base_url",
        "eval_llm_api_key",
        "eval_llm_model",
        "eval_embedding_base_url",
        "eval_embedding_api_key",
        "eval_embedding_model",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value: object) -> object:
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @property
    def resolved_eval_llm_base_url(self) -> str:
        """Judge LLM OpenAI-compatible base URL, defaulting to runtime `LLM_BASE_URL`."""
        return self.eval_llm_base_url or self.llm_base_url

    @property
    def resolved_eval_llm_api_key(self) -> SecretStr | None:
        """Judge LLM API key, defaulting to runtime `LLM_API_KEY`."""
        return self.eval_llm_api_key or self.llm_api_key

    @property
    def resolved_eval_llm_model(self) -> str:
        """Judge LLM model identifier, defaulting to runtime `LLM_MODEL`."""
        return self.eval_llm_model or self.llm_model

    @property
    def resolved_eval_embedding_base_url(self) -> str:
        """Judge embedding base URL, defaulting to runtime `EMBEDDING_BASE_URL`."""
        return self.eval_embedding_base_url or self.embedding_base_url

    @property
    def resolved_eval_embedding_api_key(self) -> SecretStr | None:
        """Judge embedding API key, defaulting to runtime `EMBEDDING_API_KEY`."""
        return self.eval_embedding_api_key or self.embedding_api_key

    @property
    def resolved_eval_embedding_model(self) -> str:
        """Judge embedding model identifier, defaulting to runtime `EMBEDDING_MODEL`."""
        return self.eval_embedding_model or self.embedding_model

    @property
    def embedding_version(self) -> str:
        """Canonical embedding version stamped onto every indexed vector chunk."""
        if self.embedding_version_override is not None:
            return self.embedding_version_override
        return f"{self.embedding_model}:{self.embedding_dimensions}"

    @property
    def is_langsmith_enabled(self) -> bool:
        """Return True when LangSmith cloud export is enabled and an API key is configured."""
        return self.langsmith_tracing and self.langsmith_api_key is not None

    @property
    def is_cloud_llm(self) -> bool:
        """Return True when the configured LLM endpoint is non-local (cloud API)."""
        lowered = self.llm_base_url.strip().lower()
        return not (
            lowered.startswith("http://localhost")
            or lowered.startswith("http://127.0.0.1")
            or lowered.startswith("https://localhost")
        )
