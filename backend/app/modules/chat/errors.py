"""Domain-specific RFC 9457 errors owned by the `chat` module."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class ChatSessionNotFoundError(AppError):
    """Raised when a requested chat session does not exist for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Chat session not found"
    code = "CHAT_SESSION_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/chat-session-not-found"


class ChatMessageValidationError(AppError):
    """Raised when an Assistant chat message is empty or malformed."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Invalid chat message"
    code = "CHAT_MESSAGE_INVALID"
    problem_type = "https://omnibrief.local/problems/chat-message-invalid"
