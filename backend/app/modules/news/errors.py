"""Domain-specific errors owned by the `news` module (`ARC-09`)."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class ArticleNotFoundError(AppError):
    """Raised when a requested Article cannot be found."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Article not found"
    code = "ARTICLE_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/article-not-found"


class SourceNotFoundError(AppError):
    """Raised when a requested Source cannot be found."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Source not found"
    code = "SOURCE_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/source-not-found"


class UnsafeSourceUrlError(AppError):
    """Raised when a custom Source URL fails outbound SSRF or scheme validation."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    title = "Unsafe source URL"
    code = "UNSAFE_SOURCE_URL"
    problem_type = "https://omnibrief.local/problems/unsafe-source-url"


class DuplicateSourceUrlError(AppError):
    """Raised when adding or updating a Source conflicts with an existing canonical URL."""

    status_code = status.HTTP_409_CONFLICT
    title = "Duplicate source URL"
    code = "DUPLICATE_SOURCE_URL"
    problem_type = "https://omnibrief.local/problems/duplicate-source-url"


class InvalidTimezoneError(AppError):
    """Raised when an unknown or malformed IANA timezone is provided."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    title = "Invalid timezone"
    code = "INVALID_TIMEZONE"
    problem_type = "https://omnibrief.local/problems/invalid-timezone"


class InvalidScraperCredentialError(AppError):
    """Raised when submitted scraper cookies or credentials fail validation."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    title = "Invalid scraper credentials"
    code = "INVALID_SCRAPER_CREDENTIALS"
    problem_type = "https://omnibrief.local/problems/invalid-scraper-credentials"
