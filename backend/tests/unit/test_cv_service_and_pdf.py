"""Unit & seam tests for Ticket 8: Master CV normalization, PDF extraction, RAG & immutability."""

from __future__ import annotations

from uuid import uuid4

import pytest
from agent.contracts.actor import AgentActor
from agent.contracts.rag import RagFilters
from agent.rag.index import InMemoryChunkStore
from agent.rag.ingestion import build_master_cv_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort

from app.core.actor import ActorContext
from app.modules.cv.domain import MAX_PDF_BYTES, TailoredCvDiffItem
from app.modules.cv.errors import (
    CvPdfExtractionError,
    CvValidationError,
    MasterCvNotFoundError,
)
from app.modules.cv.pdf_extractor import extract_text_from_pdf_bytes
from app.modules.cv.public import CvPublicFacade
from app.modules.cv.rag_indexer import RagMasterCvIndexer
from app.modules.cv.repository import InMemoryCvRepository
from app.modules.cv.service import CvService


def _build_minimal_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1", errors="replace")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def _actor() -> ActorContext:
    return ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")


async def test_pdf_extractor_parses_selectable_text_and_rejects_bad_inputs() -> None:
    pdf_bytes = _build_minimal_pdf("Senior Python LangGraph and PostgreSQL pgvector Engineer")
    extracted = extract_text_from_pdf_bytes(pdf_bytes)
    assert "Senior Python LangGraph" in extracted
    assert "pgvector" in extracted

    with pytest.raises(CvValidationError):
        extract_text_from_pdf_bytes(b"")

    with pytest.raises(CvValidationError):
        extract_text_from_pdf_bytes(b"%PDF-1.4" + b"0" * MAX_PDF_BYTES)

    with pytest.raises(CvPdfExtractionError):
        extract_text_from_pdf_bytes(b"NOT_A_PDF_HEADER")


async def test_cv_service_indexes_and_prunes_master_cv_and_keeps_it_immutable_on_tailor() -> None:
    actor = _actor()
    store = InMemoryChunkStore()
    rag_indexer = RagMasterCvIndexer(chunk_store=store)
    service = CvService(repository=InMemoryCvRepository(), rag_indexer=rag_indexer)

    saved = await service.upload_master_cv_pdf(
        actor=actor,
        filename="../secret-folder/my_resume.pdf",
        data=_build_minimal_pdf("5 years Python FastAPI LangGraph pgvector"),
    )
    assert saved.source_format == "pdf"
    assert saved.source_filename == "my_resume.pdf"
    assert saved.title == "my_resume"

    chunks = await store.list_source_chunks(owner_id=actor.user_id, domain="cv", source_id=saved.id)
    assert len(chunks) >= 1
    assert "LangGraph" in chunks[0].chunk_text

    # Re-indexing same document via build_master_cv_document produces matching hash
    doc = build_master_cv_document(
        owner_id=actor.user_id,
        master_cv_id=saved.id,
        title=saved.title,
        content_markdown=saved.content_markdown,
    )
    assert doc.content_hash == saved.content_hash

    # Saving Tailored CV never modifies Master CV content or hash
    before_hash = saved.content_hash
    before_md = saved.content_markdown
    tailored = await service.save_tailored_cv(
        actor=actor,
        job_posting_id=uuid4(),
        job_title="Senior AI Engineer",
        company="Acme AI",
        tailored_markdown="# Tailored\n- Python FastAPI LangGraph",
        diffs=[
            TailoredCvDiffItem(
                section="Summary",
                change_type="emphasized",
                before="General Python",
                after="Python FastAPI LangGraph",
                rationale="Match JD skills",
                grounded_in="master_cv",
            )
        ],
        match_summary={"overall_score": 85},
    )
    master_after = await service.get_master_cv(actor=actor)
    assert master_after is not None
    assert master_after.content_hash == before_hash
    assert master_after.content_markdown == before_md
    assert tailored.master_cv_hash == before_hash

    # Facade exposes ONLY read-only Master CV + Tailored CV methods
    facade = CvPublicFacade(service)
    assert not hasattr(facade, "upsert_master_cv_text")
    assert not hasattr(facade, "upload_master_cv_pdf")
    assert not hasattr(facade, "delete_master_cv")

    # Hybrid RAG retrieves from domain='cv' using FakeSemanticEmbeddingPort
    engine = OmniBriefQueryEngine(chunk_store=store, embedding_port=FakeSemanticEmbeddingPort())
    outcome = await engine.query(
        actor=AgentActor(user_id=actor.user_id, email=actor.email, auth_mode="cookie"),
        query="LangGraph pgvector",
        filters=doc_filters_cv(),
        top_k=3,
    )
    assert outcome.evidence
    assert outcome.evidence[0].domain == "cv"
    assert outcome.retrieval_mode in {"hybrid", "vector", "keyword"}

    # Deleting Master CV also prunes RAG chunks
    await service.delete_master_cv(actor=actor)
    remaining_chunks = await store.list_source_chunks(
        owner_id=actor.user_id, domain="cv", source_id=saved.id
    )
    assert remaining_chunks == []

    with pytest.raises(MasterCvNotFoundError):
        await service.delete_master_cv(actor=actor)


def doc_filters_cv() -> RagFilters:
    return RagFilters(domains=("cv",))
