"""In-process adapters wiring `agent/` contracts to OmniBrief module public facades."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChunkStorePort
from agent.contracts.tools import (
    ApprovalClaimResult,
    ApprovalPort,
    CvPort,
    EmailDraftItem,
    EmailDraftUpdatePreview,
    EmailItem,
    EmailLabelArchiveResult,
    EmailReadPort,
    EmailSendResult,
    EmailThreadItem,
    EmailTrashResult,
    EmailWriteCapability,
    EmailWritePort,
    JobDetailItem,
    JobItem,
    JobsPort,
    MasterCvItem,
    NewsArticleFull,
    NewsArticleItem,
    NewsPort,
    PendingApprovalItem,
    TailoredCvDiffItem,
    TailoredCvItem,
    TrendingRepoItem,
)
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.models.llm import create_chat_model
from agent.observability.tracing import LangSmithTracer
from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tools.search.web_search import HttpTavilyClient
from agent.workflows.graph import AssistantRuntime
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.actor import ActorContext
from app.modules.chat.domain import ChatStreamEvent, PendingApprovalRecord
from app.modules.chat.ports import ChatRepository
from app.modules.cv.public import (
    CvFacade,
    MasterCvNotFoundError,
    TailoredCvDiffDTO,
    TailoredCvDTO,
)
from app.modules.email.public import EmailFacade, EmailSummaryDTO
from app.modules.jobs.public import (
    JobPostingNotFoundError,
    JobPostingSummaryDTO,
    JobsFacade,
    RoleCategory,
    WorkMode,
)
from app.modules.news.public import NewsFacade

_VALID_ROLES = frozenset(
    {
        "ai_ml",
        "backend",
        "fullstack",
        "frontend",
        "data",
        "devops_cloud",
        "mobile",
        "security",
        "product_design",
        "other",
    }
)
_VALID_MODES = frozenset({"remote", "hybrid", "onsite", "unknown"})


def _actor_for_owner(owner_id: UUID, owner_email: str) -> ActorContext:
    return ActorContext(user_id=owner_id, email=owner_email, auth_mode="cookie")


def _normalize_url_key(raw: str) -> str:
    parts = urlsplit(raw.strip())
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


class FacadeNewsPort(NewsPort):
    """Bridges `agent.contracts.tools.NewsPort` to `NewsFacade` (`ARC-04`)."""

    def __init__(self, facade: NewsFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]:
        rows = await self._facade.search_news(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            limit=limit,
        )
        return [
            NewsArticleItem(
                id=item.id,
                title=item.title,
                source_name=item.source_name,
                source_type=item.source_type,
                summary=item.summary,
                canonical_url=item.canonical_url,
                tags=item.tags,
                importance_score=item.importance_score,
                signal_heat_count=item.signal_heat_count,
                published_at=item.published_at,
            )
            for item in rows
        ]

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None:
        detail = await self._facade.get_article_detail(
            actor=_actor_for_owner(owner_id, self._owner_email),
            article_id=article_id,
        )
        if detail is None:
            return None
        return NewsArticleFull(
            id=detail.id,
            title=detail.title,
            source_name=detail.source_name,
            source_type=detail.source_type,
            summary=detail.summary,
            canonical_url=detail.canonical_url,
            tags=detail.tags,
            importance_score=detail.importance_score,
            signal_heat_count=detail.signal_heat_count,
            published_at=detail.published_at,
            long_summary=detail.long_summary,
            raw_content=detail.raw_content,
        )

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]:
        repos = await self._facade.list_trending_repos(
            actor=_actor_for_owner(owner_id, self._owner_email),
            limit=limit,
        )
        return [
            TrendingRepoItem(
                id=repo.id,
                title=repo.title,
                canonical_url=repo.canonical_url,
                summary=repo.summary,
                tags=repo.tags,
                importance_score=repo.importance_score,
                published_at=repo.published_at,
                repo_full_name=repo.repo_full_name,
                language=repo.language,
                stars=repo.stars,
                stars_today=repo.stars_today,
                forks=repo.forks,
            )
            for repo in repos
        ]


def _to_email_item(item: EmailSummaryDTO) -> EmailItem:
    return EmailItem(
        id=item.id,
        gmail_message_id=item.gmail_message_id,
        thread_id=item.thread_id,
        from_name=item.from_name,
        from_email=item.from_email,
        from_domain=item.from_domain,
        subject=item.subject,
        snippet=item.snippet,
        body_clean=item.body_clean,
        received_at=item.received_at,
        is_read=item.is_read,
        tray=item.tray,
        topic=item.topic,
        urgency=item.urgency,
        is_handled=item.is_handled,
    )


def _to_job_item(item: JobPostingSummaryDTO) -> JobItem:
    return JobItem(
        id=item.id,
        primary_board=item.primary_board,
        apply_url=item.apply_url,
        title=item.title,
        company=item.company,
        location_raw=item.location_raw,
        role_category=item.role_category,
        work_mode=item.work_mode,
        seniority=item.seniority,
        employment_type=item.employment_type,
        salary_min=item.salary_min,
        salary_max=item.salary_max,
        salary_currency=item.salary_currency,
        salary_raw=item.salary_raw,
        skills=item.skills,
        status=item.status,
        is_expired=item.is_expired,
        expires_at=item.expires_at,
        posted_at=item.posted_at,
    )


class FacadeEmailReadPort(EmailReadPort):
    """Bridges `agent.contracts.tools.EmailReadPort` to `EmailFacade` (`ARC-04`)."""

    def __init__(self, facade: EmailFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        rows = await self._facade.search_emails(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            limit=max(limit * 4, 50),
        )
        filtered = rows if include_spam else [r for r in rows if r.tray != "spam"]
        return [_to_email_item(item) for item in filtered[:limit]]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        thread = await self._facade.get_email_thread(
            actor=_actor_for_owner(owner_id, self._owner_email),
            thread_id=thread_id,
        )
        if thread is None:
            return None
        return EmailThreadItem(
            thread_id=thread.thread_id,
            messages=tuple(_to_email_item(item) for item in thread.messages),
        )


class FacadeJobsPort(JobsPort):
    """Bridges `agent.contracts.tools.JobsPort` to `JobsFacade` (`ARC-04`)."""

    def __init__(self, facade: JobsFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        typed_role = cast(
            RoleCategory | None,
            role_category if role_category in _VALID_ROLES else None,
        )
        typed_mode = cast(
            WorkMode | None,
            work_mode if work_mode in _VALID_MODES else None,
        )
        rows = await self._facade.search_jobs(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            role_category=typed_role,
            work_mode=typed_mode,
            limit=limit,
        )
        return [_to_job_item(item) for item in rows]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        detail = await self._facade.get_job_detail(
            actor=_actor_for_owner(owner_id, self._owner_email),
            posting_id=posting_id,
        )
        if detail is None:
            return None
        return JobDetailItem(
            id=detail.id,
            primary_board=detail.primary_board,
            apply_url=detail.apply_url,
            title=detail.title,
            company=detail.company,
            location_raw=detail.location_raw,
            role_category=detail.role_category,
            work_mode=detail.work_mode,
            seniority=detail.seniority,
            employment_type=detail.employment_type,
            salary_min=detail.salary_min,
            salary_max=detail.salary_max,
            salary_currency=detail.salary_currency,
            salary_raw=detail.salary_raw,
            skills=detail.skills,
            status=detail.status,
            is_expired=detail.is_expired,
            expires_at=detail.expires_at,
            posted_at=detail.posted_at,
            description_clean=detail.description_clean,
            seen_sources=detail.seen_sources,
        )

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        target = _normalize_url_key(apply_url)
        rows = await self._facade.search_jobs(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query="",
            limit=100,
        )
        for row in rows:
            if _normalize_url_key(row.apply_url) == target or apply_url.strip() in row.apply_url:
                return await self.get_job_detail(owner_id=owner_id, posting_id=row.id)
        return None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        try:
            updated = await self._facade.bookmark_job(
                actor=_actor_for_owner(owner_id, self._owner_email),
                posting_id=posting_id,
            )
        except JobPostingNotFoundError as exc:
            raise LookupError("Job posting not found.") from exc
        return _to_job_item(updated)


def _to_tailored_cv_item(dto: TailoredCvDTO) -> TailoredCvItem:
    return TailoredCvItem(
        id=dto.id,
        job_posting_id=dto.job_posting_id,
        master_cv_id=dto.master_cv_id,
        master_cv_hash=dto.master_cv_hash,
        job_title=dto.job_title,
        company=dto.company,
        tailored_markdown=dto.tailored_markdown,
        diffs=tuple(
            TailoredCvDiffItem(
                section=d.section,
                change_type=d.change_type,
                before=d.before,
                after=d.after,
                rationale=d.rationale,
                grounded_in=d.grounded_in,
            )
            for d in dto.diffs
        ),
        match_summary=dict(dto.match_summary),
        confirmed_facts=dto.confirmed_facts,
        created_at=dto.created_at,
        updated_at=dto.updated_at,
    )


class FacadeCvPort(CvPort):
    """Bridges read-only `agent.contracts.tools.CvPort` to `CvFacade` (`ARC-04`)."""

    def __init__(self, facade: CvFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvItem | None:
        dto = await self._facade.get_master_cv(
            actor=_actor_for_owner(owner_id, self._owner_email),
        )
        if dto is None:
            return None
        return MasterCvItem(
            id=dto.id,
            title=dto.title,
            content_markdown=dto.content_markdown,
            source_format=dto.source_format,
            source_filename=dto.source_filename,
            content_hash=dto.content_hash,
            created_at=dto.created_at,
            updated_at=dto.updated_at,
        )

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
        dto_diffs = [
            TailoredCvDiffDTO(
                section=d.section,
                change_type=d.change_type,
                before=d.before,
                after=d.after,
                rationale=d.rationale,
                grounded_in=d.grounded_in,
            )
            for d in diffs
        ]
        try:
            saved = await self._facade.save_tailored_cv(
                actor=_actor_for_owner(owner_id, self._owner_email),
                job_posting_id=job_posting_id,
                job_title=job_title,
                company=company,
                tailored_markdown=tailored_markdown,
                diffs=dto_diffs,
                match_summary=match_summary,
                confirmed_facts=confirmed_facts or (),
            )
        except MasterCvNotFoundError as exc:
            raise LookupError("Master CV not found.") from exc
        return _to_tailored_cv_item(saved)

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvItem]:
        rows = await self._facade.list_tailored_cvs(
            actor=_actor_for_owner(owner_id, self._owner_email),
            job_posting_id=job_posting_id,
            limit=limit,
        )
        return [_to_tailored_cv_item(row) for row in rows]


class FacadeEmailWritePort(EmailWritePort):
    """Bridges `agent.contracts.tools.EmailWritePort` to `EmailFacade` (`ARC-04`)."""

    def __init__(self, facade: EmailFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def get_write_capability(self, *, owner_id: UUID) -> EmailWriteCapability:
        dto = await self._facade.get_write_capability(
            actor=_actor_for_owner(owner_id, self._owner_email)
        )
        return EmailWriteCapability(
            status=dto.status,
            can_write=dto.can_write,
            can_compose=dto.can_compose,
            can_modify=dto.can_modify,
            scopes=dto.scopes,
            write_scope_notice=dto.write_scope_notice,
        )

    async def get_email_for_action(self, *, owner_id: UUID, email_id_or_gmail_id: str) -> EmailItem:
        dto = await self._facade.get_email_for_action(
            actor=_actor_for_owner(owner_id, self._owner_email),
            email_id_or_gmail_id=email_id_or_gmail_id,
        )
        return _to_email_item(dto)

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
        dto = await self._facade.create_draft(
            actor=_actor_for_owner(owner_id, self._owner_email),
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return EmailDraftItem(
            draft_id=dto.draft_id,
            message_id=dto.message_id,
            thread_id=dto.thread_id,
            to_emails=dto.to_emails,
            cc_emails=dto.cc_emails,
            bcc_emails=dto.bcc_emails,
            subject=dto.subject,
            body_text=dto.body_text,
            version_token=dto.version_token,
            updated_at=dto.updated_at,
        )

    async def get_draft(self, *, owner_id: UUID, draft_id: str) -> EmailDraftItem:
        dto = await self._facade.get_draft(
            actor=_actor_for_owner(owner_id, self._owner_email),
            draft_id=draft_id,
        )
        return EmailDraftItem(
            draft_id=dto.draft_id,
            message_id=dto.message_id,
            thread_id=dto.thread_id,
            to_emails=dto.to_emails,
            cc_emails=dto.cc_emails,
            bcc_emails=dto.bcc_emails,
            subject=dto.subject,
            body_text=dto.body_text,
            version_token=dto.version_token,
            updated_at=dto.updated_at,
        )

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
        dto = await self._facade.preview_draft_update(
            actor=_actor_for_owner(owner_id, self._owner_email),
            draft_id=draft_id,
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return EmailDraftUpdatePreview(
            draft_id=dto.draft_id,
            thread_id=dto.thread_id,
            base_version=dto.base_version,
            to_emails=dto.to_emails,
            cc_emails=dto.cc_emails,
            bcc_emails=dto.bcc_emails,
            current_subject=dto.current_subject,
            proposed_subject=dto.proposed_subject,
            current_body=dto.current_body,
            proposed_body=dto.proposed_body,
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
        dto = await self._facade.apply_draft_update(
            actor=_actor_for_owner(owner_id, self._owner_email),
            draft_id=draft_id,
            expected_version=expected_version,
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return EmailDraftItem(
            draft_id=dto.draft_id,
            message_id=dto.message_id,
            thread_id=dto.thread_id,
            to_emails=dto.to_emails,
            cc_emails=dto.cc_emails,
            bcc_emails=dto.bcc_emails,
            subject=dto.subject,
            body_text=dto.body_text,
            version_token=dto.version_token,
            updated_at=dto.updated_at,
        )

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
        dto = await self._facade.send_email_approved(
            actor=_actor_for_owner(owner_id, self._owner_email),
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            draft_id=draft_id,
            expected_draft_version=expected_draft_version,
            to_emails=to_emails,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
        )
        return EmailSendResult(
            gmail_message_id=dto.gmail_message_id,
            thread_id=dto.thread_id,
            label_ids=dto.label_ids,
            reconciled=dto.reconciled,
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
        dto = await self._facade.label_or_archive_email(
            actor=_actor_for_owner(owner_id, self._owner_email),
            email_id_or_gmail_id=email_id_or_gmail_id,
            add_labels=add_labels,
            remove_labels=remove_labels,
            archive=archive,
        )
        return EmailLabelArchiveResult(
            email_id=dto.email_id,
            gmail_message_id=dto.gmail_message_id,
            thread_id=dto.thread_id,
            added_labels=dto.added_labels,
            removed_labels=dto.removed_labels,
            current_labels=dto.current_labels,
            archived=dto.archived,
            audit_id=dto.audit_id,
        )

    async def trash_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> EmailTrashResult:
        dto = await self._facade.trash_email_approved(
            actor=_actor_for_owner(owner_id, self._owner_email),
            approval_id=approval_id,
            email_id_or_gmail_id=email_id_or_gmail_id,
        )
        return EmailTrashResult(
            gmail_message_id=dto.gmail_message_id,
            thread_id=dto.thread_id,
            label_ids=dto.label_ids,
        )


def _to_approval_item(rec: PendingApprovalRecord) -> PendingApprovalItem:
    return PendingApprovalItem(
        id=rec.id,
        owner_id=rec.owner_id,
        session_id=rec.session_id,
        run_id=rec.run_id,
        thread_id=rec.thread_id,
        tool_name=rec.tool_name,
        args=dict(rec.args),
        args_hash=rec.args_hash,
        preview=dict(rec.preview),
        target_version=rec.target_version,
        idempotency_key=rec.idempotency_key,
        status=rec.status,
        expires_at=rec.expires_at,
        execution_result=dict(rec.execution_result) if rec.execution_result is not None else None,
        error_detail=rec.error_detail,
    )


class RepositoryApprovalPort(ApprovalPort):
    """Bridges `agent.contracts.tools.ApprovalPort` to `ChatRepository`."""

    def __init__(self, repository: ChatRepository) -> None:
        self._repo = repository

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
        from datetime import UTC

        rec = await self._repo.create_or_get_pending_approval(
            owner_id=owner_id,
            session_id=session_id,
            run_id=run_id,
            thread_id=thread_id,
            tool_name=tool_name,
            args=args,
            args_hash=args_hash,
            preview=preview,
            target_version=target_version,
            idempotency_key=idempotency_key,
            expires_at=expires_at,
            now=datetime.now(UTC),
        )
        return _to_approval_item(rec)

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalItem | None:
        rec = await self._repo.get_approval(owner_id=owner_id, approval_id=approval_id)
        return _to_approval_item(rec) if rec is not None else None

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalItem | None:
        rec = await self._repo.get_approval_by_idempotency_key(
            owner_id=owner_id, idempotency_key=idempotency_key
        )
        return _to_approval_item(rec) if rec is not None else None

    async def claim_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
    ) -> ApprovalClaimResult:
        from datetime import UTC

        outcome = await self._repo.claim_approval_for_execution(
            owner_id=owner_id,
            approval_id=approval_id,
            expected_args_hash=expected_args_hash,
            now=datetime.now(UTC),
        )
        if outcome is None:
            raise LookupError("Approval Request not found.")
        return ApprovalClaimResult(
            approval=_to_approval_item(outcome.approval),
            should_execute=outcome.should_execute,
            reason=outcome.reason,
        )

    async def mark_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: dict[str, Any],
    ) -> PendingApprovalItem | None:
        from datetime import UTC

        rec = await self._repo.mark_approval_executed(
            owner_id=owner_id,
            approval_id=approval_id,
            result=result,
            now=datetime.now(UTC),
        )
        return _to_approval_item(rec) if rec is not None else None

    async def mark_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
    ) -> PendingApprovalItem | None:
        from datetime import UTC

        rec = await self._repo.mark_approval_failed(
            owner_id=owner_id,
            approval_id=approval_id,
            error_detail=error_detail,
            now=datetime.now(UTC),
        )
        return _to_approval_item(rec) if rec is not None else None

    async def mark_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str = "",
    ) -> PendingApprovalItem | None:
        from datetime import UTC

        rec = await self._repo.mark_approval_rejected(
            owner_id=owner_id,
            approval_id=approval_id,
            reason=reason,
            now=datetime.now(UTC),
        )
        return _to_approval_item(rec) if rec is not None else None

    async def mark_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
    ) -> PendingApprovalItem | None:
        from datetime import UTC

        rec = await self._repo.mark_approval_expired(
            owner_id=owner_id,
            approval_id=approval_id,
            now=datetime.now(UTC),
        )
        return _to_approval_item(rec) if rec is not None else None


class InProcessChatAgentRunner:
    """`ChatAgentRunner` executing the separated `agent.workflows.graph.AssistantRuntime`."""

    def __init__(self, *, runtime: AssistantRuntime) -> None:
        self._runtime = runtime

    async def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        auth_mode: Literal["cookie", "dev_auto_login"] = actor.auth_mode
        agent_actor = AgentActor(
            user_id=actor.user_id,
            email=actor.email,
            auth_mode=auth_mode,
            tenant_id=actor.tenant_id,
        )
        async for ev in self._runtime.astream_turn(
            actor=agent_actor,
            session_id=str(session_id),
            user_message=user_message,
        ):
            yield ChatStreamEvent(
                kind=ev.kind,
                data=dict(ev.data),
            )

    async def resume_approval(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        approval_id: UUID,
        decision: Literal["approve", "reject"],
        reason: str = "",
    ) -> dict[str, object]:
        auth_mode: Literal["cookie", "dev_auto_login"] = actor.auth_mode
        agent_actor = AgentActor(
            user_id=actor.user_id,
            email=actor.email,
            auth_mode=auth_mode,
            tenant_id=actor.tenant_id,
        )
        result = await self._runtime.invoke_resume_approval(
            actor=agent_actor,
            session_id=str(session_id),
            approval_id=str(approval_id),
            decision=decision,
            reason=reason,
        )
        return {
            "answer": result.answer,
            "evidence": list(result.evidence),
            "route_trace": list(result.route_trace),
            "status": result.status,
        }


def build_inprocess_chat_runner(
    *,
    owner_email: str,
    news_facade: NewsFacade,
    email_facade: EmailFacade,
    jobs_facade: JobsFacade,
    cv_facade: CvFacade | None = None,
    chat_repository: ChatRepository | None = None,
    async_engine: AsyncEngine | None = None,
    agent_settings: AgentSettings | None = None,
    checkpointer: Any = None,
) -> InProcessChatAgentRunner:
    """Construct the in-process Phase 4 `AssistantRuntime` wired via `contracts/` ports."""
    resolved_settings = agent_settings if agent_settings is not None else AgentSettings()
    chunk_store: ChunkStorePort = (
        PostgresPgVectorChunkStore(engine=async_engine)
        if async_engine is not None
        else InMemoryChunkStore()
    )
    embedder = OpenAICompatibleEmbeddingAdapter(settings=resolved_settings)
    tracer = LangSmithTracer(settings=resolved_settings)
    chat_model = create_chat_model(resolved_settings)
    query_engine = OmniBriefQueryEngine(
        chunk_store=chunk_store,
        embedding_port=embedder,
        chat_model=chat_model,
        tracer=tracer,
        max_top_k=resolved_settings.max_rag_top_k,
        is_cloud_llm=resolved_settings.is_cloud_llm,
        allow_cloud_for_email=resolved_settings.allow_cloud_for_email,
        allow_cloud_for_cv=resolved_settings.allow_cloud_for_cv,
    )
    runtime = AssistantRuntime(
        settings=resolved_settings,
        chat_model=chat_model,
        query_engine=query_engine,
        news_port=FacadeNewsPort(news_facade, owner_email=owner_email),
        email_port=FacadeEmailReadPort(email_facade, owner_email=owner_email),
        jobs_port=FacadeJobsPort(jobs_facade, owner_email=owner_email),
        web_search_port=HttpTavilyClient(settings=resolved_settings),
        cv_port=FacadeCvPort(cv_facade, owner_email=owner_email) if cv_facade is not None else None,
        cv_llm=chat_model,
        email_write_port=FacadeEmailWritePort(email_facade, owner_email=owner_email),
        approval_port=(
            RepositoryApprovalPort(chat_repository) if chat_repository is not None else None
        ),
        tracer=tracer,
        checkpointer=checkpointer,
    )
    return InProcessChatAgentRunner(runtime=runtime)
