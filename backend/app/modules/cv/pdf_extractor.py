"""Safe bounded PDF text extraction for Master CV uploads using `pypdf`."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader

from app.modules.cv.domain import MAX_PDF_BYTES, MAX_PDF_PAGES, normalize_cv_markdown
from app.modules.cv.errors import CvPdfExtractionError, CvValidationError

_MULTI_BLANK_RE = re.compile(r"\n{3,}")


def extract_text_from_pdf_bytes(data: bytes) -> str:
    """Validate and extract plain text from bounded PDF bytes without leaking parser internals."""
    if not data:
        raise CvValidationError("Uploaded PDF file is empty.")
    if len(data) > MAX_PDF_BYTES:
        mb = MAX_PDF_BYTES // (1024 * 1024)
        raise CvValidationError(f"Uploaded PDF exceeds the {mb} MB cap.")
    if b"%PDF-" not in data[:1024]:
        raise CvPdfExtractionError("Uploaded file is not a valid PDF document.")

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except Exception as exc:
        raise CvPdfExtractionError("Unable to parse the uploaded PDF document.") from exc

    if reader.is_encrypted:
        raise CvPdfExtractionError(
            "Encrypted or password-protected PDFs are not supported. Upload an unlocked PDF."
        )

    pages = reader.pages
    if len(pages) == 0:
        raise CvPdfExtractionError("Uploaded PDF contains no readable pages.")
    if len(pages) > MAX_PDF_PAGES:
        raise CvValidationError(f"Uploaded PDF exceeds the {MAX_PDF_PAGES}-page limit.")

    extracted_pages: list[str] = []
    for page in pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            raise CvPdfExtractionError(
                "Failed to extract text from one or more PDF pages."
            ) from exc
        cleaned = text.strip()
        if cleaned:
            extracted_pages.append(cleaned)

    combined = _MULTI_BLANK_RE.sub("\n\n", "\n\n".join(extracted_pages)).strip()
    if not combined:
        raise CvPdfExtractionError(
            "No selectable text could be extracted from the PDF. Paste Markdown or text instead."
        )

    try:
        return normalize_cv_markdown(combined)
    except ValueError as exc:
        raise CvValidationError("Extracted PDF text exceeds maximum CV length limits.") from exc
