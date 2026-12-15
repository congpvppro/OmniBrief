"""Authenticated HTTP endpoints for Master CV & Tailored CVs (`/api/v1/cv/*`)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status

from app.bootstrap import get_cv_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.cv.domain import MAX_PDF_BYTES
from app.modules.cv.errors import CvValidationError
from app.modules.cv.schemas import (
    MasterCvLookupResponse,
    MasterCvResponse,
    TailoredCvListResponse,
    TailoredCvResponse,
    UpsertMasterCvRequest,
)
from app.modules.cv.service import CvService

router = APIRouter(prefix="/cv", tags=["cv"])


@router.get("/master", response_model=MasterCvLookupResponse)
async def get_master_cv(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
) -> MasterCvLookupResponse:
    """Return the verified Owner's Master CV if stored."""
    record = await service.get_master_cv(actor=actor)
    return MasterCvLookupResponse(
        master_cv=MasterCvResponse.from_record(record) if record is not None else None
    )


@router.put("/master", response_model=MasterCvResponse)
async def upsert_master_cv(
    payload: UpsertMasterCvRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
) -> MasterCvResponse:
    """Create or update the Owner's Master CV from Markdown or plain text."""
    saved = await service.upsert_master_cv_text(
        actor=actor,
        title=payload.title,
        content_markdown=payload.content_markdown,
        source_format=payload.source_format,
        source_filename=payload.source_filename,
    )
    return MasterCvResponse.from_record(saved)


@router.post("/master/upload-pdf", response_model=MasterCvResponse)
async def upload_master_cv_pdf(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str | None, Form(max_length=200)] = None,
) -> MasterCvResponse:
    """Extract selectable text from an uploaded PDF and save it as Master CV."""
    raw = await file.read(MAX_PDF_BYTES + 1)
    if len(raw) > MAX_PDF_BYTES:
        mb = MAX_PDF_BYTES // (1024 * 1024)
        raise CvValidationError(f"Uploaded PDF exceeds the {mb} MB cap.")
    saved = await service.upload_master_cv_pdf(
        actor=actor,
        filename=file.filename,
        data=raw,
        title=title,
    )
    return MasterCvResponse.from_record(saved)


@router.delete("/master", status_code=status.HTTP_204_NO_CONTENT)
async def delete_master_cv(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
) -> Response:
    """Delete the Owner's Master CV and remove its indexed RAG chunks."""
    await service.delete_master_cv(actor=actor)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tailored", response_model=TailoredCvListResponse)
async def list_tailored_cvs(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
    job_posting_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TailoredCvListResponse:
    """List Tailored CVs generated for Job Postings owned by the verified Owner."""
    rows = await service.list_tailored_cvs(
        actor=actor,
        job_posting_id=job_posting_id,
        limit=limit,
    )
    return TailoredCvListResponse(items=[TailoredCvResponse.from_record(row) for row in rows])


@router.get("/tailored/{tailored_cv_id}", response_model=TailoredCvResponse)
async def get_tailored_cv(
    tailored_cv_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
) -> TailoredCvResponse:
    """Retrieve one Tailored CV by ID including its structured diffs and match summary."""
    record = await service.get_tailored_cv(actor=actor, tailored_cv_id=tailored_cv_id)
    return TailoredCvResponse.from_record(record)


@router.delete("/tailored/{tailored_cv_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tailored_cv(
    tailored_cv_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[CvService, Depends(get_cv_service)],
) -> Response:
    """Delete one Tailored CV owned by the verified Owner."""
    await service.delete_tailored_cv(actor=actor, tailored_cv_id=tailored_cv_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
