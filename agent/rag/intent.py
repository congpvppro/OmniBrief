"""Structured IntentRouter classifying domain scope, privacy, and clarification need."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Literal

from agent.contracts.rag import ChatModelPort, CorpusDomain
from agent.prompts.intent import INTENT_SYSTEM_PROMPT

logger = logging.getLogger("omnibrief.agent.rag.intent")

TaskType = Literal["qa", "search", "comparison", "action", "clarify"]

_VAGUE_PHRASES = frozenset(
    {
        "help",
        "giup",
        "giúp",
        "giúp tôi",
        "giup toi",
        "tìm giúp",
        "tim giup",
        "tìm cái đó",
        "tim cai do",
        "check this",
        "xem giúp",
        "xem giup",
        "hi",
        "hello",
        "xin chào",
        "xin chao",
    }
)
_EMAIL_KEYWORDS = (
    "email",
    "gmail",
    "inbox",
    "thư",
    "hộp thư",
    "hop thu",
    "recruiter",
    "nhà tuyển dụng",
    "nha tuyen dung",
    "reply",
    "phỏng vấn",
    "phong van",
    "thread",
    "sender",
    "người gửi",
    "nguoi gui",
    "trả lời",
    "soạn",
    "nháp",
    "draft",
    "gửi mail",
    "gửi email",
    "send email",
    "xóa mail",
    "xóa email",
    "delete email",
    "trash",
    "thùng rác",
    "gắn nhãn",
    "nhãn",
    "label",
    "archive",
    "lưu trữ",
)
_CV_KEYWORDS = (
    "cv",
    "resume",
    "hồ sơ",
    "ho so",
    "tailor",
    "cv match",
    "chỉnh sửa cv",
    "sửa cv",
    "so khớp",
)
_JOBS_KEYWORDS = (
    "job",
    "việc",
    "viec",
    "jd",
    "tuyển dụng",
    "tuyen dung",
    "remote",
    "onsite",
    "hybrid",
    "salary",
    "lương",
    "luong",
    "bookmark",
    "save job",
    "lưu job",
    "luu job",
    "engineer",
    "ứng tuyển",
    "ung tuyen",
)
_NEWS_KEYWORDS = (
    "news",
    "tin",
    "bài viết",
    "bai viet",
    "article",
    "brief",
    "repo",
    "github",
    "trending",
    "paper",
    "openai",
    "anthropic",
    "claude",
    "deepseek",
    "langgraph",
    "ai",
    "llm",
    "model",
    "benchmark",
    "web",
)
_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)


@dataclass(frozen=True)
class IntentClassification:
    """Structured routing output consumed by the Unified `StateGraph`."""

    task_type: TaskType
    domains: tuple[CorpusDomain, ...]
    is_private: bool
    needs_clarification: bool
    clarification_question: str | None = None


def _heuristic_classify(query: str) -> IntentClassification:
    cleaned = query.strip()
    lowered = cleaned.lower()
    tokens = _TOKEN_RE.findall(lowered)

    has_email = any(kw in lowered for kw in _EMAIL_KEYWORDS)
    has_cv = any(kw in lowered for kw in _CV_KEYWORDS)
    has_jobs = any(kw in lowered for kw in _JOBS_KEYWORDS)
    has_news = any(kw in lowered for kw in _NEWS_KEYWORDS)

    domains: list[CorpusDomain] = []
    if has_news:
        domains.append("news")
    if has_jobs:
        domains.append("jobs")
    if has_email:
        domains.append("email")
    if has_cv:
        domains.append("cv")

    is_private = has_email or has_cv
    is_vague = (
        lowered in _VAGUE_PHRASES
        or (len(tokens) <= 2 and not domains)
        or (len(cleaned) <= 12 and not domains)
    )
    if is_vague:
        return IntentClassification(
            task_type="clarify",
            domains=("news", "jobs", "email"),
            is_private=is_private,
            needs_clarification=True,
            clarification_question=(
                "Bạn muốn mình tìm trong **AI News**, **Jobs**, hay **Emails**? "
                "Hãy nêu rõ chủ đề, công ty hoặc người gửi nhé."
            ),
        )

    if not domains:
        domains = ["news", "jobs"]
    task_type: TaskType = (
        "comparison"
        if any(kw in lowered for kw in ("so sánh", "compare", "vs", "khác nhau"))
        else (
            "action"
            if any(
                kw in lowered
                for kw in (
                    "bookmark",
                    "lưu",
                    "save",
                    "tailor",
                    "chỉnh sửa cv",
                    "sửa cv",
                    "soạn",
                    "nháp",
                    "draft",
                    "gửi",
                    "send",
                    "xóa",
                    "delete",
                    "trash",
                    "thùng rác",
                    "nhãn",
                    "label",
                    "archive",
                )
            )
            else "search"
        )
    )
    return IntentClassification(
        task_type=task_type,
        domains=tuple(domains),
        is_private=is_private,
        needs_clarification=False,
    )


class IntentRouter:
    """Classifies queries into structured domain/privacy/clarification routing."""

    def __init__(self, *, chat_model: ChatModelPort | None = None) -> None:
        self._chat_model = chat_model

    async def classify(self, query: str) -> IntentClassification:
        baseline = _heuristic_classify(query)
        if baseline.needs_clarification or self._chat_model is None:
            return baseline
        if not self._chat_model.is_configured:
            return baseline

        try:
            response = await self._chat_model.complete(
                messages=[
                    {"role": "system", "content": INTENT_SYSTEM_PROMPT},
                    {"role": "user", "content": query.strip()},
                ],
                temperature=0.0,
            )
            parsed = json.loads(response.content.strip())
            if not isinstance(parsed, dict):
                return baseline
        except Exception as exc:
            logger.warning(
                "intent_router_llm_fallback",
                extra={"error_type": type(exc).__name__},
            )
            return baseline

        raw_domains = parsed.get("domains")
        valid_domains: list[CorpusDomain] = []
        if isinstance(raw_domains, list):
            for item in raw_domains:
                val = str(item).strip().lower()
                if val == "news":
                    valid_domains.append("news")
                elif val == "jobs":
                    valid_domains.append("jobs")
                elif val == "email":
                    valid_domains.append("email")
                elif val == "cv":
                    valid_domains.append("cv")

        merged_domains = tuple(dict.fromkeys(valid_domains or list(baseline.domains)))
        # Privacy invariant: never allow LLM output to downgrade a private signal
        is_private = bool(parsed.get("is_private", False)) or baseline.is_private
        if any(dom in {"email", "cv"} for dom in merged_domains):
            is_private = True

        needs_clarify = bool(parsed.get("needs_clarification", False))
        raw_task = str(parsed.get("task_type", baseline.task_type)).strip().lower()
        task_type: TaskType = (
            raw_task  # type: ignore[assignment]
            if raw_task in {"qa", "search", "comparison", "action", "clarify"}
            else baseline.task_type
        )
        clar_q = parsed.get("clarification_question")
        return IntentClassification(
            task_type=task_type,
            domains=merged_domains,
            is_private=is_private,
            needs_clarification=needs_clarify,
            clarification_question=str(clar_q) if isinstance(clar_q, str) and clar_q else None,
        )
