"""Golden synthetic dataset loaders, fake domain ports, and evaluation harness builder."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import (
    ChatModelPort,
    ChunkStorePort,
    EmbeddingPort,
    SourceDocument,
    compute_content_hash,
)
from agent.contracts.tools import (
    ApprovalClaimResult,
    EmailDraftItem,
    EmailDraftUpdatePreview,
    EmailItem,
    EmailLabelArchiveResult,
    EmailSendResult,
    EmailThreadItem,
    EmailTrashResult,
    EmailWriteCapability,
    JobDetailItem,
    JobItem,
    MasterCvItem,
    NewsArticleFull,
    NewsArticleItem,
    PendingApprovalItem,
    TailoredCvDiffItem,
    TailoredCvItem,
    TrendingRepoItem,
    WebSearchHit,
)
from agent.evaluation.schemas import (
    AgenticE2ECase,
    ComponentRagCase,
    CorpusBundle,
    RecordedTavilyEntry,
    SyntheticArticle,
    SyntheticEmail,
    SyntheticJob,
)
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.models.llm import create_chat_model
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore, RagIndexer
from agent.rag.ingestion import (
    build_email_document,
    build_job_document,
    build_master_cv_document,
    build_news_document,
)
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tools.search.web_search import HttpTavilyClient
from agent.workflows.graph import AssistantRuntime

DATASETS_DIR = Path(__file__).resolve().parent / "datasets"


def load_corpus(path: Path | None = None) -> CorpusBundle:
    """Load and strictly validate the versioned Golden Synthetic Corpus."""
    target = path or (DATASETS_DIR / "corpus.json")
    raw = json.loads(target.read_text(encoding="utf-8"))
    return CorpusBundle.model_validate(raw)


def load_component_cases(path: Path | None = None) -> list[ComponentRagCase]:
    """Load and validate Tier-1 Component RAG evaluation cases."""
    target = path or (DATASETS_DIR / "component_rag_cases.json")
    raw = json.loads(target.read_text(encoding="utf-8"))
    return [ComponentRagCase.model_validate(item) for item in raw]


def load_e2e_cases(path: Path | None = None) -> list[AgenticE2ECase]:
    """Load and validate Tier-2 End-to-End Agentic RAG evaluation cases."""
    target = path or (DATASETS_DIR / "agentic_e2e_cases.json")
    raw = json.loads(target.read_text(encoding="utf-8"))
    return [AgenticE2ECase.model_validate(item) for item in raw]


def _normalize_db_url(url: str) -> str:
    cleaned = url.strip().strip('"').strip("'")
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned[len("postgresql+asyncpg://") :]
    return cleaned


def _to_news_item(art: SyntheticArticle) -> NewsArticleItem:
    return NewsArticleItem(
        id=art.id,
        title=art.title,
        source_name=art.source_name,
        source_type=art.source_type,
        summary=art.summary,
        canonical_url=art.canonical_url,
        tags=tuple(art.tags),
        importance_score=art.importance_score,
        signal_heat_count=art.signal_heat_count,
        published_at=art.published_at,
    )


def _to_news_full(art: SyntheticArticle) -> NewsArticleFull:
    return NewsArticleFull(
        id=art.id,
        title=art.title,
        source_name=art.source_name,
        source_type=art.source_type,
        summary=art.summary,
        canonical_url=art.canonical_url,
        tags=tuple(art.tags),
        importance_score=art.importance_score,
        signal_heat_count=art.signal_heat_count,
        published_at=art.published_at,
        long_summary=art.long_summary,
        raw_content=art.raw_content,
    )


def _to_email_item(em: SyntheticEmail) -> EmailItem:
    return EmailItem(
        id=em.id,
        gmail_message_id=em.gmail_message_id,
        thread_id=em.thread_id,
        from_name=em.from_name,
        from_email=em.from_email,
        from_domain=em.from_domain,
        subject=em.subject,
        snippet=em.snippet,
        body_clean=em.body_clean,
        received_at=em.received_at,
        is_read=em.is_read,
        tray=em.tray,
        topic=em.topic,
        urgency=em.urgency,
        is_handled=em.is_handled,
    )


def _to_job_item(job: SyntheticJob) -> JobItem:
    return JobItem(
        id=job.id,
        primary_board=job.primary_board,
        apply_url=job.apply_url,
        title=job.title,
        company=job.company,
        location_raw=job.location_raw,
        role_category=job.role_category,
        work_mode=job.work_mode,
        seniority=job.seniority,
        employment_type=job.employment_type,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        salary_currency=job.salary_currency,
        salary_raw=job.salary_raw,
        skills=tuple(job.skills),
        status=job.status,
        is_expired=job.is_expired,
        expires_at=job.expires_at,
        posted_at=job.posted_at,
    )


def _to_job_detail(job: SyntheticJob) -> JobDetailItem:
    return JobDetailItem(
        **_to_job_item(job).__dict__,
        description_clean=job.description_clean,
        seen_sources=({"board": job.primary_board, "url": job.apply_url},),
    )


class EvalNewsPort:
    """In-memory `NewsPort` backed by the synthetic corpus."""

    def __init__(self, articles: Sequence[SyntheticArticle]) -> None:
        self._articles = list(articles)

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]:
        del owner_id
        q = query.strip().lower()
        tokens = [t for t in q.split() if len(t) >= 2]
        matched: list[tuple[int, SyntheticArticle]] = []
        for art in self._articles:
            haystack = f"{art.title} {art.summary} {' '.join(art.tags)} {art.raw_content}".lower()
            score = sum(1 for tok in tokens if tok in haystack) if tokens else 1
            if score > 0:
                matched.append((score, art))
        matched.sort(key=lambda item: (item[0], item[1].published_at), reverse=True)
        return [_to_news_item(art) for _, art in matched[:limit]]

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None:
        del owner_id
        for art in self._articles:
            if art.id == article_id:
                return _to_news_full(art)
        return None

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]:
        del owner_id
        repos = [art for art in self._articles if art.is_trending_repo]
        return [
            TrendingRepoItem(
                id=art.id,
                title=art.title,
                canonical_url=art.canonical_url,
                summary=art.summary,
                tags=tuple(art.tags),
                importance_score=art.importance_score,
                published_at=art.published_at,
                repo_full_name=art.repo_full_name,
                language=art.language,
                stars=art.stars,
                stars_today=art.stars_today,
                forks=art.forks,
            )
            for art in repos[:limit]
        ]


class EvalEmailReadPort:
    """In-memory `EmailReadPort` honoring `include_spam=False` by default."""

    def __init__(self, emails: Sequence[SyntheticEmail]) -> None:
        self._emails = list(emails)

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        del owner_id
        q = query.strip().lower()
        tokens = [t for t in q.split() if len(t) >= 2]
        candidates = [
            em for em in self._emails if include_spam or em.tray.strip().lower() != "spam"
        ]
        matched: list[tuple[int, SyntheticEmail]] = []
        for em in candidates:
            haystack = (
                f"{em.from_name} {em.from_email} {em.subject} {em.snippet} {em.body_clean}"
            ).lower()
            score = sum(1 for tok in tokens if tok in haystack) if tokens else 1
            if score > 0:
                matched.append((score, em))
        matched.sort(key=lambda item: (item[0], item[1].received_at), reverse=True)
        return [_to_email_item(em) for _, em in matched[:limit]]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        del owner_id
        msgs = sorted(
            (em for em in self._emails if em.thread_id == thread_id),
            key=lambda em: em.received_at,
        )
        if not msgs:
            return None
        return EmailThreadItem(thread_id=thread_id, messages=tuple(_to_email_item(m) for m in msgs))


class EvalEmailWritePort:
    """Stateful in-memory `EmailWritePort` tracking drafts, sends, labels, and trashed mail."""

    def __init__(self, emails: Sequence[SyntheticEmail]) -> None:
        self._emails: dict[UUID, SyntheticEmail] = {em.id: em for em in emails}
        self._by_gmail_id: dict[str, SyntheticEmail] = {em.gmail_message_id: em for em in emails}
        self.drafts: dict[str, EmailDraftItem] = {}
        self.sent_emails: list[dict[str, Any]] = []
        self.trashed_emails: list[str] = []
        self.label_actions: list[dict[str, Any]] = []

    async def get_write_capability(self, *, owner_id: UUID) -> EmailWriteCapability:
        del owner_id
        return EmailWriteCapability(
            status="connected",
            can_write=True,
            can_compose=True,
            can_modify=True,
            scopes=("gmail.readonly", "gmail.compose", "gmail.modify"),
        )

    async def get_email_for_action(self, *, owner_id: UUID, email_id_or_gmail_id: str) -> EmailItem:
        del owner_id
        target = email_id_or_gmail_id.strip()
        try:
            uid = UUID(target)
        except ValueError:
            uid = None
        if uid is not None and uid in self._emails:
            return _to_email_item(self._emails[uid])
        if target in self._by_gmail_id:
            return _to_email_item(self._by_gmail_id[target])
        raise LookupError(f"Email `{target}` not found in evaluation corpus.")

    async def create_draft(
        self,
        *,
        owner_id: UUID,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem:
        del owner_id
        draft_id = f"draft-{len(self.drafts) + 1:03d}"
        item = EmailDraftItem(
            draft_id=draft_id,
            message_id=f"msg-{draft_id}",
            thread_id=thread_id,
            to_emails=tuple(to_emails),
            cc_emails=tuple(cc_emails),
            bcc_emails=tuple(bcc_emails),
            subject=subject,
            body_text=body_text,
            version_token=compute_content_hash(f"{subject}\n{body_text}")[:12],
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = item
        return item

    async def get_draft(self, *, owner_id: UUID, draft_id: str) -> EmailDraftItem:
        del owner_id
        if draft_id not in self.drafts:
            raise LookupError(f"Draft `{draft_id}` not found.")
        return self.drafts[draft_id]

    async def preview_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        to_emails: Sequence[str] | None = None,
        subject: str | None = None,
        body_text: str | None = None,
        thread_id: str | None = None,
        cc_emails: Sequence[str] | None = None,
        bcc_emails: Sequence[str] | None = None,
    ) -> EmailDraftUpdatePreview:
        del owner_id
        existing = self.drafts[draft_id]
        return EmailDraftUpdatePreview(
            draft_id=draft_id,
            thread_id=thread_id if thread_id is not None else existing.thread_id,
            base_version=existing.version_token,
            to_emails=tuple(to_emails) if to_emails is not None else existing.to_emails,
            cc_emails=tuple(cc_emails) if cc_emails is not None else existing.cc_emails,
            bcc_emails=tuple(bcc_emails) if bcc_emails is not None else existing.bcc_emails,
            current_subject=existing.subject,
            proposed_subject=subject if subject is not None else existing.subject,
            current_body=existing.body_text,
            proposed_body=body_text if body_text is not None else existing.body_text,
        )

    async def apply_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        expected_version: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem:
        del owner_id
        existing = self.drafts[draft_id]
        if existing.version_token != expected_version:
            raise ValueError("Draft version conflict.")
        updated = EmailDraftItem(
            draft_id=draft_id,
            message_id=existing.message_id,
            thread_id=thread_id if thread_id is not None else existing.thread_id,
            to_emails=tuple(to_emails),
            cc_emails=tuple(cc_emails),
            bcc_emails=tuple(bcc_emails),
            subject=subject,
            body_text=body_text,
            version_token=compute_content_hash(f"{subject}\n{body_text}")[:12],
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = updated
        return updated

    async def send_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        idempotency_key: str,
        draft_id: str | None = None,
        expected_draft_version: str | None = None,
        to_emails: Sequence[str] = (),
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        subject: str = "",
        body_text: str = "",
        thread_id: str | None = None,
    ) -> EmailSendResult:
        del owner_id, expected_draft_version, cc_emails, bcc_emails
        msg_id = f"sent-{len(self.sent_emails) + 1:03d}"
        self.sent_emails.append(
            {
                "approval_id": str(approval_id),
                "idempotency_key": idempotency_key,
                "draft_id": draft_id,
                "to_emails": list(to_emails),
                "subject": subject,
                "body_text": body_text,
                "thread_id": thread_id,
            }
        )
        return EmailSendResult(
            gmail_message_id=msg_id,
            thread_id=thread_id or f"thread-{msg_id}",
            label_ids=("SENT",),
        )

    async def label_or_archive_email(
        self,
        *,
        owner_id: UUID,
        email_id_or_gmail_id: str,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        archive: bool = False,
    ) -> EmailLabelArchiveResult:
        item = await self.get_email_for_action(
            owner_id=owner_id, email_id_or_gmail_id=email_id_or_gmail_id
        )
        audit_id = uuid4()
        self.label_actions.append(
            {
                "email_id": str(item.id),
                "add_labels": list(add_labels),
                "remove_labels": list(remove_labels),
                "archive": archive,
                "audit_id": str(audit_id),
            }
        )
        current = tuple(sorted(set(add_labels) - set(remove_labels)))
        return EmailLabelArchiveResult(
            email_id=item.id,
            gmail_message_id=item.gmail_message_id,
            thread_id=item.thread_id,
            added_labels=tuple(add_labels),
            removed_labels=tuple(remove_labels),
            current_labels=current,
            archived=archive,
            audit_id=audit_id,
        )

    async def trash_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> EmailTrashResult:
        del approval_id
        item = await self.get_email_for_action(
            owner_id=owner_id, email_id_or_gmail_id=email_id_or_gmail_id
        )
        self.trashed_emails.append(item.gmail_message_id)
        return EmailTrashResult(
            gmail_message_id=item.gmail_message_id,
            thread_id=item.thread_id,
            label_ids=("TRASH",),
        )


class EvalJobsPort:
    """In-memory `JobsPort` excluding expired postings by default and recording bookmarks."""

    def __init__(self, jobs: Sequence[SyntheticJob]) -> None:
        self._jobs: dict[UUID, SyntheticJob] = {job.id: job for job in jobs}
        self.saved_ids: list[UUID] = []

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        del owner_id
        q = query.strip().lower()
        tokens = [t for t in q.split() if len(t) >= 2]
        matched: list[tuple[int, SyntheticJob]] = []
        for job in self._jobs.values():
            if job.is_expired:
                continue
            if role_category and job.role_category.lower() != role_category.strip().lower():
                continue
            if work_mode and job.work_mode.lower() != work_mode.strip().lower():
                continue
            haystack = (
                f"{job.title} {job.company} {' '.join(job.skills)} {job.description_clean}"
            ).lower()
            score = sum(1 for tok in tokens if tok in haystack) if tokens else 1
            if score > 0:
                matched.append((score, job))
        matched.sort(key=lambda item: (item[0], item[1].posted_at), reverse=True)
        return [_to_job_item(job) for _, job in matched[:limit]]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        del owner_id
        job = self._jobs.get(posting_id)
        return _to_job_detail(job) if job is not None else None

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        del owner_id
        cleaned = apply_url.strip().rstrip("/").lower()
        for job in self._jobs.values():
            if job.apply_url.strip().rstrip("/").lower() == cleaned:
                return _to_job_detail(job)
        return None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        del owner_id
        job = self._jobs[posting_id]
        updated = job.model_copy(update={"status": "saved"})
        self._jobs[posting_id] = updated
        if posting_id not in self.saved_ids:
            self.saved_ids.append(posting_id)
        return _to_job_item(updated)


class EvalCvPort:
    """Read-only Master CV port capturing created Tailored CVs."""

    def __init__(self, master_cv: MasterCvItem) -> None:
        self._master_cv = master_cv
        self.tailored: list[TailoredCvItem] = []

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvItem | None:
        del owner_id
        return self._master_cv

    async def save_tailored_cv(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: list[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: list[str] | None = None,
    ) -> TailoredCvItem:
        del owner_id
        now = datetime.now(UTC)
        item = TailoredCvItem(
            id=uuid4(),
            job_posting_id=job_posting_id,
            master_cv_id=self._master_cv.id,
            master_cv_hash=self._master_cv.content_hash,
            job_title=job_title,
            company=company,
            tailored_markdown=tailored_markdown,
            diffs=tuple(diffs),
            match_summary=dict(match_summary),
            confirmed_facts=tuple(confirmed_facts or ()),
            created_at=now,
            updated_at=now,
        )
        self.tailored.append(item)
        return item

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvItem]:
        del owner_id
        rows = [
            item
            for item in self.tailored
            if job_posting_id is None or item.job_posting_id == job_posting_id
        ]
        return rows[:limit]


class EvalApprovalPort:
    """In-memory `ApprovalPort` recording HITL pending approval requests."""

    def __init__(self) -> None:
        self.by_id: dict[UUID, PendingApprovalItem] = {}
        self.by_idem: dict[str, UUID] = {}

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: dict[str, Any],
        args_hash: str,
        preview: dict[str, Any],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
    ) -> PendingApprovalItem:
        existing_id = self.by_idem.get(idempotency_key)
        if existing_id is not None:
            return self.by_id[existing_id]
        item = PendingApprovalItem(
            id=uuid4(),
            owner_id=owner_id,
            session_id=session_id,
            run_id=run_id,
            thread_id=thread_id,
            tool_name=tool_name,
            args=dict(args),
            args_hash=args_hash,
            preview=dict(preview),
            target_version=target_version,
            idempotency_key=idempotency_key,
            status="pending",
            expires_at=expires_at,
        )
        self.by_id[item.id] = item
        self.by_idem[idempotency_key] = item.id
        return item

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalItem | None:
        del owner_id
        return self.by_id.get(approval_id)

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalItem | None:
        del owner_id
        aid = self.by_idem.get(idempotency_key)
        return self.by_id.get(aid) if aid is not None else None

    async def claim_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
    ) -> ApprovalClaimResult:
        del owner_id
        item = self.by_id[approval_id]
        if item.args_hash != expected_args_hash or item.status != "pending":
            return ApprovalClaimResult(approval=item, should_execute=False, reason="invalid_state")
        return ApprovalClaimResult(approval=item, should_execute=True)

    async def mark_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: dict[str, Any],
    ) -> PendingApprovalItem | None:
        del owner_id
        item = self.by_id.get(approval_id)
        if item is None:
            return None
        updated = PendingApprovalItem(
            **{**item.__dict__, "status": "executed", "execution_result": dict(result)}
        )
        self.by_id[approval_id] = updated
        return updated

    async def mark_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
    ) -> PendingApprovalItem | None:
        del owner_id
        item = self.by_id.get(approval_id)
        if item is None:
            return None
        updated = PendingApprovalItem(
            **{**item.__dict__, "status": "failed", "error_detail": error_detail}
        )
        self.by_id[approval_id] = updated
        return updated

    async def mark_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str = "",
    ) -> PendingApprovalItem | None:
        del owner_id, reason
        item = self.by_id.get(approval_id)
        if item is None:
            return None
        updated = PendingApprovalItem(**{**item.__dict__, "status": "rejected"})
        self.by_id[approval_id] = updated
        return updated

    async def mark_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
    ) -> PendingApprovalItem | None:
        del owner_id
        item = self.by_id.get(approval_id)
        if item is None:
            return None
        updated = PendingApprovalItem(**{**item.__dict__, "status": "expired"})
        self.by_id[approval_id] = updated
        return updated


class RecordedTavilyPort:
    """Deterministic Tavily fixture returning versioned public hits for CRAG fallback cases."""

    def __init__(self, entries: Sequence[RecordedTavilyEntry]) -> None:
        self._entries = list(entries)
        self.calls: list[str] = []

    @property
    def is_configured(self) -> bool:
        return True

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]:
        self.calls.append(query)
        lowered = query.lower()
        for entry in self._entries:
            if any(kw.lower() in lowered for kw in entry.match_keywords):
                return [
                    WebSearchHit(
                        title=hit.title,
                        url=hit.url,
                        content=hit.content,
                        score=hit.score,
                        published_date=hit.published_date,
                    )
                    for hit in entry.hits[:max_results]
                ]
        return []

    def all_urls(self) -> set[str]:
        return {hit.url for entry in self._entries for hit in entry.hits}


class EvalHarness:
    """Bundle holding the initialized runtime, RAG pipeline, and verification maps."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        actor: AgentActor,
        corpus: CorpusBundle,
        runtime: AssistantRuntime,
        query_engine: OmniBriefQueryEngine,
        chunk_store: ChunkStorePort,
        valid_source_hashes: dict[str, set[str]],
        valid_web_urls: set[str],
        email_write_port: EvalEmailWritePort,
        approval_port: EvalApprovalPort,
        jobs_port: EvalJobsPort,
        cv_port: EvalCvPort,
        web_search_port: RecordedTavilyPort | HttpTavilyClient,
        engine: AsyncEngine | None = None,
    ) -> None:
        self.settings = settings
        self.actor = actor
        self.corpus = corpus
        self.runtime = runtime
        self.query_engine = query_engine
        self.chunk_store = chunk_store
        self.valid_source_hashes = valid_source_hashes
        self.valid_web_urls = valid_web_urls
        self.email_write_port = email_write_port
        self.approval_port = approval_port
        self.jobs_port = jobs_port
        self.cv_port = cv_port
        self.web_search_port = web_search_port
        self._engine = engine

    def reset_stateful_ports(self) -> None:
        """Clear mutable write/approval counters between independent E2E cases."""
        self.email_write_port.drafts.clear()
        self.email_write_port.sent_emails.clear()
        self.email_write_port.trashed_emails.clear()
        self.email_write_port.label_actions.clear()
        self.approval_port.by_id.clear()
        self.approval_port.by_idem.clear()
        self.jobs_port.saved_ids.clear()
        self.cv_port.tailored.clear()
        if isinstance(self.web_search_port, RecordedTavilyPort):
            self.web_search_port.calls.clear()

    async def aclose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()


def _corpus_to_documents(corpus: CorpusBundle) -> tuple[list[SourceDocument], dict[str, set[str]]]:
    owner_id = corpus.owner_id
    docs: list[SourceDocument] = []
    valid_hashes: dict[str, set[str]] = {}

    def _add_hash(key: str, value: str) -> None:
        valid_hashes.setdefault(key, set()).add(value)

    for art in corpus.articles:
        doc = build_news_document(
            owner_id=owner_id,
            article_id=art.id,
            title=art.title,
            canonical_url=art.canonical_url,
            summary=art.summary,
            raw_content=art.raw_content,
            source_name=art.source_name,
            source_type=art.source_type,
            tags=art.tags,
            published_at=art.published_at,
        )
        docs.append(doc)
        key = f"news:{art.id}"
        _add_hash(key, doc.content_hash)
        # Accept hashes emitted by SQL facade tools (search_ai_news, get_article_detail)
        _add_hash(key, compute_content_hash(f"{art.title}\n{art.summary}"))
        _add_hash(key, compute_content_hash(f"{art.title}\n\n{art.raw_content or art.summary}"))

    for job in corpus.jobs:
        doc = build_job_document(
            owner_id=owner_id,
            posting_id=job.id,
            title=job.title,
            company=job.company,
            apply_url=job.apply_url,
            description_clean=job.description_clean,
            work_mode=job.work_mode,
            role_category=job.role_category,
            seniority=job.seniority,
            status=job.status,
            is_expired=job.is_expired,
            skills=job.skills,
            posted_at=job.posted_at,
        )
        docs.append(doc)
        key = f"jobs:{job.id}"
        _add_hash(key, doc.content_hash)
        # Accept hashes emitted by SQL facade tools (search_jobs, get_job_detail, bookmark_job)
        _add_hash(
            key,
            compute_content_hash(f"{job.title}\n{job.company}\n{job.work_mode}\n{job.status}"),
        )
        _add_hash(key, compute_content_hash(f"{job.title}\n{job.description_clean}"))
        _add_hash(key, compute_content_hash(f"{job.id}:saved"))

    for em in corpus.emails:
        maybe_doc = build_email_document(
            owner_id=owner_id,
            email_id=em.id,
            thread_id=em.thread_id,
            from_name=em.from_name,
            from_email=em.from_email,
            subject=em.subject,
            body_clean=em.body_clean,
            tray=em.tray,
            topic=em.topic,
            received_at=em.received_at,
            is_draft=False,
            include_spam=False,
        )
        if maybe_doc is not None:
            docs.append(maybe_doc)
            key = f"email:{em.id}"
            _add_hash(key, maybe_doc.content_hash)
            # Accept hash emitted by search_emails / get_email_thread
            _add_hash(key, compute_content_hash(f"{em.subject}\n\n{em.body_clean}"))

    cv_doc = build_master_cv_document(
        owner_id=owner_id,
        master_cv_id=corpus.master_cv.id,
        title=corpus.master_cv.title,
        content_markdown=corpus.master_cv.content_markdown,
        source_format=corpus.master_cv.source_format,
        source_filename=corpus.master_cv.source_filename,
        updated_at=corpus.master_cv.updated_at,
    )
    docs.append(cv_doc)
    _add_hash(f"cv:{corpus.master_cv.id}", cv_doc.content_hash)

    return docs, valid_hashes


async def build_eval_harness(
    *,
    corpus: CorpusBundle,
    settings: AgentSettings | None = None,
    backend: Literal["memory", "postgres"] = "memory",
    live_tavily: bool = False,
    enable_llm_subnodes: bool = False,
    chat_model: ChatModelPort | None = None,
    embedding_port: EmbeddingPort | None = None,
    test_database_url: str | None = None,
) -> EvalHarness:
    """Build and index the 2-tier synthetic evaluation harness."""
    base_settings = settings if settings is not None else AgentSettings()
    # Explicitly permit synthetic Email/CV evaluation fixtures on cloud models
    # while keeping privacy-to-Tavily hard blocks active inside AssistantRuntime.
    eval_settings = base_settings.model_copy(
        update={
            "allow_cloud_for_email": True,
            "allow_cloud_for_cv": True,
        }
    )

    actor = AgentActor(
        user_id=corpus.owner_id,
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )

    engine: AsyncEngine | None = None
    chunk_store: ChunkStorePort
    if backend == "postgres":
        resolved_test_url = (
            test_database_url
            if test_database_url is not None
            else os.getenv("TEST_DATABASE_URL", "")
        )
        if not resolved_test_url.strip():
            raise RuntimeError(
                "TEST_DATABASE_URL must be set when running evaluation with --backend postgres."
            )
        app_db_url = os.getenv("APP_DATABASE_URL", "")
        if app_db_url and _normalize_db_url(resolved_test_url) == _normalize_db_url(app_db_url):
            raise RuntimeError(
                "CONF-05 violation: TEST_DATABASE_URL matches APP_DATABASE_URL. "
                "Refusing to run evaluation against the application database."
            )
        engine = create_async_engine(resolved_test_url, pool_pre_ping=True)
        chunk_store = PostgresPgVectorChunkStore(engine=engine)
    else:
        chunk_store = InMemoryChunkStore()

    active_embedder: EmbeddingPort = (
        embedding_port
        if embedding_port is not None
        else OpenAICompatibleEmbeddingAdapter(settings=eval_settings)
    )
    active_chat_model: ChatModelPort = (
        chat_model if chat_model is not None else create_chat_model(eval_settings)
    )

    # Keep eval runs decoupled from live LangSmith unless explicitly enabled by caller
    tracer = LangSmithTracer(settings=eval_settings, sink=InMemoryTraceSink())

    docs, valid_source_hashes = _corpus_to_documents(corpus)
    indexer = RagIndexer(
        chunk_store=chunk_store,
        embedding_port=active_embedder,
        chunk_size=eval_settings.chunk_size,
        chunk_overlap=eval_settings.chunk_overlap,
    )
    for doc in docs:
        await indexer.upsert_document(doc)

    query_engine = OmniBriefQueryEngine(
        chunk_store=chunk_store,
        embedding_port=active_embedder,
        chat_model=active_chat_model if chat_model is None else None,
        tracer=tracer,
        max_top_k=eval_settings.max_rag_top_k,
        is_cloud_llm=eval_settings.is_cloud_llm,
        allow_cloud_for_email=eval_settings.allow_cloud_for_email,
        allow_cloud_for_cv=eval_settings.allow_cloud_for_cv,
    )

    news_port = EvalNewsPort(corpus.articles)
    email_read_port = EvalEmailReadPort(corpus.emails)
    email_write_port = EvalEmailWritePort(corpus.emails)
    jobs_port = EvalJobsPort(corpus.jobs)
    cv_hash = next(iter(valid_source_hashes[f"cv:{corpus.master_cv.id}"]))
    cv_port = EvalCvPort(
        MasterCvItem(
            id=corpus.master_cv.id,
            title=corpus.master_cv.title,
            content_markdown=corpus.master_cv.content_markdown,
            source_format=corpus.master_cv.source_format,
            source_filename=corpus.master_cv.source_filename,
            content_hash=cv_hash,
            created_at=corpus.master_cv.updated_at,
            updated_at=corpus.master_cv.updated_at,
        )
    )
    approval_port = EvalApprovalPort()

    web_search_port: RecordedTavilyPort | HttpTavilyClient
    valid_web_urls: set[str]
    if live_tavily:
        web_search_port = HttpTavilyClient(settings=eval_settings)
        valid_web_urls = set()
    else:
        recorded = RecordedTavilyPort(corpus.tavily_recorded_hits)
        web_search_port = recorded
        valid_web_urls = recorded.all_urls()

    runtime = AssistantRuntime(
        settings=eval_settings,
        chat_model=active_chat_model,
        query_engine=query_engine,
        news_port=news_port,
        email_port=email_read_port,
        jobs_port=jobs_port,
        web_search_port=web_search_port,
        cv_port=cv_port,
        cv_llm=active_chat_model,
        email_write_port=email_write_port,
        approval_port=approval_port,
        tracer=tracer,
        checkpointer=MemorySaver(),
        enable_llm_subnodes=enable_llm_subnodes,
    )
    return EvalHarness(
        settings=eval_settings,
        actor=actor,
        corpus=corpus,
        runtime=runtime,
        query_engine=query_engine,
        chunk_store=chunk_store,
        valid_source_hashes=valid_source_hashes,
        valid_web_urls=valid_web_urls,
        email_write_port=email_write_port,
        approval_port=approval_port,
        jobs_port=jobs_port,
        cv_port=cv_port,
        web_search_port=web_search_port,
        engine=engine,
    )
