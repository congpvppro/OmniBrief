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


class ApprovalNotFoundError(AppError):
    """Raised when an Approval Request cannot be found for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Approval request not found"
    code = "APPROVAL_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/approval-not-found"


class ApprovalExpiredError(AppError):
    """Raised when an Approval Request has expired before Owner confirmation."""

    status_code = status.HTTP_409_CONFLICT
    title = "Approval request expired"
    code = "APPROVAL_EXPIRED"
    problem_type = "https://omnibrief.local/problems/approval-expired"


class ApprovalAlreadyDecidedError(AppError):
    """Raised when attempting to modify an already rejected or failed Approval Request."""

    status_code = status.HTTP_409_CONFLICT
    title = "Approval request already decided"
    code = "APPROVAL_ALREADY_DECIDED"
    problem_type = "https://omnibrief.local/problems/approval-already-decided"


class ApprovalHashMismatchError(AppError):
    """Raised when caller's expected `args_hash` does not match the bound Approval Request."""

    status_code = status.HTTP_409_CONFLICT
    title = "Approval arguments hash mismatch"
    code = "APPROVAL_HASH_MISMATCH"
    problem_type = "https://omnibrief.local/problems/approval-hash-mismatch"
