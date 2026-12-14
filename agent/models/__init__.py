"""LLM and embedding model adapters for `agent/` (`ADR-0010`)."""

from __future__ import annotations

from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.models.llm import GroqOpenAICompatibleChatModel, create_chat_model

__all__ = [
    "GroqOpenAICompatibleChatModel",
    "OpenAICompatibleEmbeddingAdapter",
    "create_chat_model",
]
