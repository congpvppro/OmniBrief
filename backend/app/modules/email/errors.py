"""Domain-specific errors owned by the `email` module (`ARC-09`)."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class GmailOAuthNotConfiguredError(AppError):
    """Raised when Gmail OAuth endpoints are invoked without client credentials configured."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    title = "Gmail OAuth not configured"
    code = "GMAIL_OAUTH_NOT_CONFIGURED"
    problem_type = "https://omnibrief.local/problems/gmail-oauth-not-configured"


class GmailOAuthStateError(AppError):
    """Raised when the OAuth CSRF state or encrypted PKCE cookie is missing or invalid."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Invalid Gmail OAuth state"
    code = "GMAIL_OAUTH_STATE_INVALID"
    problem_type = "https://omnibrief.local/problems/gmail-oauth-state-invalid"


class GmailOAuthScopeError(AppError):
    """Raised when Google returns a scope set violating Phase 2 read-only constraints."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Invalid Gmail OAuth scope"
    code = "GMAIL_OAUTH_SCOPE_INVALID"
    problem_type = "https://omnibrief.local/problems/gmail-oauth-scope-invalid"


class GmailOAuthExchangeError(AppError):
    """Raised when Google OAuth authorization, token exchange, or profile lookup fails."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Gmail OAuth exchange failed"
    code = "GMAIL_OAUTH_UPSTREAM_ERROR"
    problem_type = "https://omnibrief.local/problems/gmail-oauth-upstream-error"


class GmailInvalidGrantError(AppError):
    """Internal/domain signal when Google reports `invalid_grant` on token refresh."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail authorization expired"
    code = "GMAIL_INVALID_GRANT"
    problem_type = "https://omnibrief.local/problems/gmail-invalid-grant"


class GmailNotConnectedError(AppError):
    """Raised when an email sync or token operation requires an active Gmail connection."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail account not connected"
    code = "GMAIL_NOT_CONNECTED"
    problem_type = "https://omnibrief.local/problems/gmail-not-connected"


class GmailReauthRequiredError(AppError):
    """Raised when stored Gmail authorization has expired or been revoked (`needs_reauth`)."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail reconnection required"
    code = "GMAIL_REAUTH_REQUIRED"
    problem_type = "https://omnibrief.local/problems/gmail-reauth-required"


class EmailNotFoundError(AppError):
    """Raised when a requested Email cannot be found for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Email not found"
    code = "EMAIL_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/email-not-found"


class GmailUnauthorizedError(AppError):
    """Internal/domain signal when Gmail REST API returns HTTP 401 for an access token."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail access token unauthorized"
    code = "GMAIL_UNAUTHORIZED"
    problem_type = "https://omnibrief.local/problems/gmail-unauthorized"


class GmailHistoryExpiredError(AppError):
    """Internal/domain signal when Gmail `history.list` returns 404 for expired `historyId`."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail history cursor expired"
    code = "GMAIL_HISTORY_EXPIRED"
    problem_type = "https://omnibrief.local/problems/gmail-history-expired"


class GmailApiError(AppError):
    """Raised when the Gmail REST API fails after bounded retries or rejects a request."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Gmail API request failed"
    code = "GMAIL_API_UPSTREAM_ERROR"
    problem_type = "https://omnibrief.local/problems/gmail-api-upstream-error"


class ClassifierError(AppError):
    """Base error raised when email triage classification fails."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Email classification failed"
    code = "EMAIL_CLASSIFIER_ERROR"
    problem_type = "https://omnibrief.local/problems/email-classifier-error"


class ClassifierNotConfiguredError(ClassifierError):
    """Raised when the configured email classifier provider lacks an API key."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    title = "Email classifier not configured"
    code = "EMAIL_CLASSIFIER_NOT_CONFIGURED"
    problem_type = "https://omnibrief.local/problems/email-classifier-not-configured"


class ClassifierAuthError(ClassifierError):
    """Raised when the classifier provider rejects credentials (HTTP 401/403)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Email classifier authentication failed"
    code = "EMAIL_CLASSIFIER_AUTH_ERROR"
    problem_type = "https://omnibrief.local/problems/email-classifier-auth-error"


class ClassifierRateLimitError(ClassifierError):
    """Raised when the classifier provider enforces rate limiting (HTTP 429)."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    title = "Email classifier rate-limited"
    code = "EMAIL_CLASSIFIER_RATE_LIMITED"
    problem_type = "https://omnibrief.local/problems/email-classifier-rate-limited"

    def __init__(
        self,
        detail: str = "Email classifier rate-limited (HTTP 429).",
        *,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class ClassifierOutputError(ClassifierError):
    """Raised when the classifier provider returns malformed or invalid structured output."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Email classifier returned invalid output"
    code = "EMAIL_CLASSIFIER_OUTPUT_ERROR"
    problem_type = "https://omnibrief.local/problems/email-classifier-output-error"


class GmailWriteScopeRequiredError(AppError):
    """Raised when a Gmail write operation is attempted on a `gmail.readonly` connection."""

    status_code = status.HTTP_403_FORBIDDEN
    title = "Gmail write permissions required"
    code = "GMAIL_WRITE_SCOPE_REQUIRED"
    problem_type = "https://omnibrief.local/problems/gmail-write-scope-required"


class GmailDraftNotFoundError(AppError):
    """Raised when a Gmail Draft cannot be located in the Owner's Gmail mailbox."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Gmail draft not found"
    code = "GMAIL_DRAFT_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/gmail-draft-not-found"


class GmailDraftVersionConflictError(AppError):
    """Raised when a Gmail Draft changed upstream before applying an edit or sending."""

    status_code = status.HTTP_409_CONFLICT
    title = "Gmail draft version conflict"
    code = "GMAIL_DRAFT_VERSION_CONFLICT"
    problem_type = "https://omnibrief.local/problems/gmail-draft-version-conflict"


class GmailSendTimeoutError(AppError):
    """Internal/domain signal raised when sending a Gmail message times out in transit."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    title = "Gmail send timed out"
    code = "GMAIL_SEND_TIMEOUT"
    problem_type = "https://omnibrief.local/problems/gmail-send-timeout"


class GmailPermanentDeleteForbiddenError(AppError):
    """Raised if permanent Gmail deletion (`messages.delete`) is ever requested (`SAFE-01`)."""

    status_code = status.HTTP_403_FORBIDDEN
    title = "Permanent Gmail deletion is forbidden"
    code = "GMAIL_PERMANENT_DELETE_FORBIDDEN"
    problem_type = "https://omnibrief.local/problems/gmail-permanent-delete-forbidden"
