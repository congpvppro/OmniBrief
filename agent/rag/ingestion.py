"""LlamaIndex document builders and SentenceSplitter chunking for OmniBrief corpora."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from llama_index.core.node_parser import SentenceSplitter
from llama_index.core.schema import Document

from agent.contracts.rag import ChunkRecord, SourceDocument, compute_content_hash

_SENTENCE_SPLIT_RE = re.compile(r"[^.!?\n]+(?:[.!?]+|\n+|$)")


def _bilingual_sentence_splitter(text: str) -> list[str]:
    """Deterministic EN/VI sentence splitter avoiding NLTK hardlink cache reads."""
    parts = [segment for segment in _SENTENCE_SPLIT_RE.findall(text) if segment.strip()]
    return parts if parts else [text]


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def build_news_document(
    *,
    owner_id: UUID,
    article_id: UUID,
    title: str,
    canonical_url: str,
    summary: str,
    raw_content: str,
    source_name: str,
    source_type: str,
    tags: Sequence[str] = (),
    published_at: datetime | None = None,
) -> SourceDocument:
    """Normalize an AI News Article into a versioned `SourceDocument`."""
    body_text = raw_content.strip() or summary.strip() or title.strip()
    full_text = f"{title.strip()}\n\n{body_text}" if title.strip() else body_text
    return SourceDocument(
        owner_id=owner_id,
        domain="news",
        source_id=article_id,
        title=title.strip(),
        body=full_text,
        content_hash=compute_content_hash(full_text),
        canonical_url=canonical_url.strip() or None,
        published_at=_to_utc(published_at),
        metadata={
            "source_name": source_name.strip(),
            "source_type": source_type.strip(),
            "tags": [t.strip() for t in tags if t.strip()],
        },
    )


def build_job_document(
    *,
    owner_id: UUID,
    posting_id: UUID,
    title: str,
    company: str,
    apply_url: str,
    description_clean: str,
    work_mode: str = "unknown",
    role_category: str = "other",
    seniority: str = "unknown",
    status: str = "new",
    is_expired: bool = False,
    skills: Sequence[str] = (),
    posted_at: datetime | None = None,
) -> SourceDocument:
    """Normalize a Job Posting into a versioned `SourceDocument`."""
    header = f"{title.strip()} at {company.strip()}" if company.strip() else title.strip()
    body_text = description_clean.strip() or header
    full_text = f"{header}\n\n{body_text}" if header and body_text != header else body_text
    normalized_mode = work_mode.strip().lower() or "unknown"
    normalized_status = status.strip().lower() or "new"
    version_basis = (
        f"{full_text}\n"
        f"[state:status={normalized_status};expired={is_expired};mode={normalized_mode}]"
    )
    return SourceDocument(
        owner_id=owner_id,
        domain="jobs",
        source_id=posting_id,
        title=header,
        body=full_text,
        content_hash=compute_content_hash(version_basis),
        canonical_url=apply_url.strip() or None,
        published_at=_to_utc(posted_at),
        metadata={
            "company": company.strip(),
            "work_mode": normalized_mode,
            "role_category": role_category.strip().lower() or "other",
            "seniority": seniority.strip().lower() or "unknown",
            "status": normalized_status,
            "is_expired": is_expired,
            "skills": [s.strip() for s in skills if s.strip()],
        },
    )


def build_email_document(
    *,
    owner_id: UUID,
    email_id: UUID,
    thread_id: str,
    from_name: str,
    from_email: str,
    subject: str,
    body_clean: str,
    tray: str | None = None,
    topic: str | None = None,
    received_at: datetime | None = None,
    is_draft: bool = False,
    include_spam: bool = False,
) -> SourceDocument | None:
    """Normalize a sanitized Email into a `SourceDocument`, excluding spam and drafts by default."""
    if is_draft:
        return None
    normalized_tray = tray.strip().lower() if tray else None
    if normalized_tray == "spam" and not include_spam:
        return None

    clean_subject = subject.strip()
    clean_body = body_clean.strip()
    if not clean_subject and not clean_body:
        return None
    full_text = f"{clean_subject}\n\n{clean_body}".strip() if clean_subject else clean_body
    normalized_topic = topic.strip().lower() if topic else None
    version_basis = f"{full_text}\n[state:tray={normalized_tray};topic={normalized_topic}]"

    return SourceDocument(
        owner_id=owner_id,
        domain="email",
        source_id=email_id,
        title=clean_subject or f"Email from {from_email.strip()}",
        body=full_text,
        content_hash=compute_content_hash(version_basis),
        canonical_url=None,
        published_at=_to_utc(received_at),
        metadata={
            "thread_id": thread_id.strip(),
            "from_name": from_name.strip(),
            "from_email": from_email.strip(),
            "tray": normalized_tray or "unclassified",
            "topic": normalized_topic or "general",
        },
    )


def build_master_cv_document(
    *,
    owner_id: UUID,
    master_cv_id: UUID,
    title: str,
    content_markdown: str,
    source_format: str = "markdown",
    source_filename: str | None = None,
    updated_at: datetime | None = None,
) -> SourceDocument:
    """Normalize an Owner's Master CV into a versioned `SourceDocument` (`domain='cv'`)."""
    clean_body = content_markdown.strip()
    clean_title = title.strip() or "Master CV"
    full_text = f"{clean_title}\n\n{clean_body}".strip() if clean_body else clean_title
    return SourceDocument(
        owner_id=owner_id,
        domain="cv",
        source_id=master_cv_id,
        title=clean_title,
        body=full_text,
        content_hash=compute_content_hash(clean_body or full_text),
        canonical_url=None,
        published_at=_to_utc(updated_at),
        metadata={
            "source_format": source_format.strip().lower() or "markdown",
            "source_filename": source_filename or "",
        },
    )


def split_source_document(
    doc: SourceDocument,
    *,
    chunk_size: int = 512,
    chunk_overlap: int = 64,
    embedding_version: str = "pending",
) -> list[ChunkRecord]:
    """Split a `SourceDocument` using LlamaIndex `SentenceSplitter` into versioned chunks."""
    cleaned_body = doc.body.strip()
    if not cleaned_body:
        return []

    overlap = min(chunk_overlap, max(0, chunk_size // 4))
    splitter = SentenceSplitter(
        chunk_size=chunk_size,
        chunk_overlap=overlap,
        chunking_tokenizer_fn=_bilingual_sentence_splitter,
        include_metadata=False,
    )
    llama_doc = Document(
        text=cleaned_body,
        doc_id=f"{doc.domain}:{doc.source_id}",
    )
    nodes = splitter.get_nodes_from_documents([llama_doc])
    chunks: list[ChunkRecord] = []
    for node in nodes:
        text = node.get_content().strip()
        if not text:
            continue
        chunks.append(
            ChunkRecord(
                id=uuid4(),
                owner_id=doc.owner_id,
                domain=doc.domain,
                source_id=doc.source_id,
                content_hash=doc.content_hash,
                chunk_index=len(chunks),
                locator=f"chunk:{len(chunks)}",
                chunk_text=text,
                source_title=doc.title,
                canonical_url=doc.canonical_url,
                embedding_version=embedding_version,
                embedding=None,
                published_at=_to_utc(doc.published_at),
                metadata=dict(doc.metadata),
            )
        )
    return chunks
