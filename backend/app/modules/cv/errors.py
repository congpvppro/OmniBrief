"""Domain-specific RFC 9457 errors owned by the `cv` module."""

from __future__ import annotations

from fastapi import status

from app.core.errors import AppError


class MasterCvNotFoundError(AppError):
    """Raised when the verified Owner does not have a Master CV stored yet."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Master CV not found"
    code = "MASTER_CV_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/master-cv-not-found"


class TailoredCvNotFoundError(AppError):
    """Raised when a requested Tailored CV does not exist for the verified Owner."""

    status_code = status.HTTP_404_NOT_FOUND
    title = "Tailored CV not found"
    code = "TAILORED_CV_NOT_FOUND"
    problem_type = "https://omnibrief.local/problems/tailored-cv-not-found"


class CvValidationError(AppError):
    """Raised when CV input text, format, or PDF size fails validation."""

    status_code = status.HTTP_400_BAD_REQUEST
    title = "Invalid CV input"
    code = "CV_VALIDATION_ERROR"
    problem_type = "https://omnibrief.local/problems/cv-validation-error"


class CvPdfExtractionError(AppError):
    """Raised when an uploaded PDF cannot be parsed or yields no selectable text."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    title = "PDF extraction failed"
    code = "CV_PDF_EXTRACTION_ERROR"
    problem_type = "https://omnibrief.local/problems/cv-pdf-extraction-error"
