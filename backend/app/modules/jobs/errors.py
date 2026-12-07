"""Domain-specific RFC 9457 errors owned by the `jobs` module."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class JobWatchNotFoundError(AppError):
    """Raised when a requested Job Watch cannot be found for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Job watch not found"
    code = "JOB_WATCH_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/job-watch-not-found"


class JobPostingNotFoundError(AppError):
    """Raised when a requested Job Posting cannot be found for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Job posting not found"
    code = "JOB_POSTING_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/job-posting-not-found"


class UnsafeJobWatchUrlError(AppError):
    """Raised when a Job Watch ATS URL violates outbound SSRF safety policies."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Unsafe ATS board URL"
    code = "JOB_WATCH_URL_UNSAFE"
    problem_type = "https://omnibrief.local/problems/job-watch-url-unsafe"


class InvalidJobWatchConfigError(AppError):
    """Raised when a Job Watch or onboarding payload contains invalid selections."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Invalid Job Watch configuration"
    code = "JOB_WATCH_CONFIG_INVALID"
    problem_type = "https://omnibrief.local/problems/job-watch-config-invalid"
