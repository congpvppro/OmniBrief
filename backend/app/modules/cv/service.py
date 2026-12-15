"""Application service owned by the `cv` module (`ARC-04`, `CONF-01`)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from app.core.actor import ActorContext
from app.core.logging import log_event
from app.modules.cv.domain import (
    MasterCvRecord,
    SourceFormat,
    TailoredCvDiffItem,
    TailoredCvRecord,
    compute_cv_content_hash,
    normalize_cv_markdown,
    sanitize_filename,
)
from app.modules.cv.errors import (
    CvValidationError,
    MasterCvNotFoundError,
    TailoredCvNotFoundError,
)
from app.modules.cv.pdf_extractor import extract_text_from_pdf_bytes
from app.modules.cv.ports import CvRagIndexerPort, CvRepository

logger = logging.getLogger("omnibrief.cv")


class CvService:
    """Authoritative application service owning Master CV and Tailored CV snapshots."""

    def __init__(
        self,
        *,
        repository: CvRepository,
        rag_indexer: CvRagIndexerPort | None = None,
    ) -> None:
        self._repo = repository
        self._rag_indexer = rag_indexer

    async def get_master_cv(self, *, actor: ActorContext) -> MasterCvRecord | None:
        """Return the Owner's current Master CV or None."""
        return await self._repo.get_master_cv(owner_id=actor.user_id)

    async def upsert_master_cv_text(
        self,
        *,
        actor: ActorContext,
        title: str,
        content_markdown: str,
        source_format: SourceFormat = "markdown",
        source_filename: str | None = None,
    ) -> MasterCvRecord:
        """Normalize, hash, persist Master CV, and incrementally sync its RAG chunks."""
        try:
            normalized = normalize_cv_markdown(content_markdown)
        except ValueError as exc:
            raise CvValidationError(
                "Master CV content is invalid or exceeds length limits."
            ) from exc

        clean_title = title.strip() or "Master CV"
        safe_filename = sanitize_filename(source_filename)
        content_hash = compute_cv_content_hash(normalized)
        now = datetime.now(UTC)

        saved = await self._repo.upsert_master_cv(
            owner_id=actor.user_id,
            title=clean_title[:200],
            content_markdown=normalized,
            source_format=source_format,
            source_filename=safe_filename,
            content_hash=content_hash,
            now=now,
        )

        if self._rag_indexer is not None:
            try:
                await self._rag_indexer.index_master_cv(saved)
            except Exception as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "cv_rag_index_failed",
                    owner_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                )
        return saved

    async def upload_master_cv_pdf(
        self,
        *,
        actor: ActorContext,
        filename: str | None,
        data: bytes,
        title: str | None = None,
    ) -> MasterCvRecord:
        """Extract selectable text from PDF bytes and store it as the Owner's Master CV."""
        extracted = await asyncio.to_thread(extract_text_from_pdf_bytes, data)
        safe_name = sanitize_filename(filename) or "master-cv.pdf"
        resolved_title = (title or "").strip()
        if not resolved_title:
            stem = safe_name[:-4] if safe_name.lower().endswith(".pdf") else safe_name
            resolved_title = stem.strip() or "Master CV"

        return await self.upsert_master_cv_text(
            actor=actor,
            title=resolved_title,
            content_markdown=extracted,
            source_format="pdf",
            source_filename=safe_name,
        )

    async def delete_master_cv(self, *, actor: ActorContext) -> None:
        """Delete the Owner's Master CV and prune its RAG chunks."""
        existing = await self._repo.get_master_cv(owner_id=actor.user_id)
        if existing is None:
            raise MasterCvNotFoundError("Master CV does not exist for this Owner.")
        deleted = await self._repo.delete_master_cv(owner_id=actor.user_id)
        if not deleted:
            raise MasterCvNotFoundError("Master CV does not exist for this Owner.")
        if self._rag_indexer is not None:
            try:
                await self._rag_indexer.delete_master_cv_chunks(
                    owner_id=actor.user_id,
                    master_cv_id=existing.id,
                )
            except Exception as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "cv_rag_prune_failed",
                    owner_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                )

    async def save_tailored_cv(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: Sequence[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: Sequence[str] = (),
    ) -> TailoredCvRecord:
        """Persist a Tailored CV snapshot without ever mutating Master CV."""
        master = await self._repo.get_master_cv(owner_id=actor.user_id)
        if master is None:
            raise MasterCvNotFoundError("Upload or save a Master CV before creating a Tailored CV.")

        try:
            normalized_tailored = normalize_cv_markdown(tailored_markdown)
        except ValueError as exc:
            raise CvValidationError("Tailored CV markdown is invalid or empty.") from exc

        now = datetime.now(UTC)
        return await self._repo.create_tailored_cv(
            owner_id=actor.user_id,
            job_posting_id=job_posting_id,
            master_cv_id=master.id,
            master_cv_hash=master.content_hash,
            job_title=job_title.strip() or "Job Posting",
            company=company.strip() or "Company",
            tailored_markdown=normalized_tailored,
            diffs=diffs,
            match_summary=match_summary,
            confirmed_facts=[f.strip() for f in confirmed_facts if f.strip()],
            now=now,
        )

    async def list_tailored_cvs(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID | None = None,
        limit: int = 50,
    ) -> list[TailoredCvRecord]:
        """List Tailored CVs owned by the verified Owner."""
        return await self._repo.list_tailored_cvs(
            owner_id=actor.user_id,
            job_posting_id=job_posting_id,
            limit=limit,
        )

    async def get_tailored_cv(
        self, *, actor: ActorContext, tailored_cv_id: UUID
    ) -> TailoredCvRecord:
        """Load one Tailored CV owned by the verified Owner."""
        record = await self._repo.get_tailored_cv(
            owner_id=actor.user_id,
            tailored_cv_id=tailored_cv_id,
        )
        if record is None:
            raise TailoredCvNotFoundError("Tailored CV not found for this Owner.")
        return record

    async def delete_tailored_cv(self, *, actor: ActorContext, tailored_cv_id: UUID) -> None:
        """Delete one Tailored CV owned by the verified Owner."""
        deleted = await self._repo.delete_tailored_cv(
            owner_id=actor.user_id,
            tailored_cv_id=tailored_cv_id,
        )
        if not deleted:
            raise TailoredCvNotFoundError("Tailored CV not found for this Owner.")
