"""HTTP API contract tests for `/api/v1/cv/*` (RFC 9457 auth, PDF upload, Tailored CVs)."""

from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.cv.domain import TailoredCvDiffItem
from app.modules.cv.repository import InMemoryCvRepository
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_llm_settings,
    make_test_settings,
)


def _minimal_pdf(text: str) -> bytes:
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


def _build_test_app() -> tuple[FastAPI, InMemoryCvRepository]:
    cv_repo = InMemoryCvRepository()
    app = create_app(
        settings=make_test_settings(env="development", dev_auto_login=False),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        cv_repository=cv_repo,
    )
    return app, cv_repo


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


async def test_cv_endpoints_require_authenticated_owner() -> None:
    app, _ = _build_test_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            for method, path in (
                ("GET", "/api/v1/cv/master"),
                ("PUT", "/api/v1/cv/master"),
                ("POST", "/api/v1/cv/master/upload-pdf"),
                ("DELETE", "/api/v1/cv/master"),
                ("GET", "/api/v1/cv/tailored"),
                ("GET", f"/api/v1/cv/tailored/{uuid4()}"),
                ("DELETE", f"/api/v1/cv/tailored/{uuid4()}"),
            ):
                resp = await client.request(method, path)
                assert resp.status_code == 401
                assert "application/problem+json" in resp.headers["content-type"]
                assert resp.json()["code"] == "AUTH_REQUIRED"


async def test_cv_master_crud_pdf_upload_and_tailored_endpoints() -> None:
    app, _cv_repo = _build_test_app()
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            await _login_owner(client)

            # Empty initially
            get_empty = await client.get("/api/v1/cv/master")
            assert get_empty.status_code == 200
            assert get_empty.json() == {"master_cv": None}

            # Upload PDF extracts text
            pdf_bytes = _minimal_pdf("Backend Python FastAPI PostgreSQL LangGraph experience")
            upload_resp = await client.post(
                "/api/v1/cv/master/upload-pdf",
                files={"file": ("owner-resume.pdf", pdf_bytes, "application/pdf")},
                data={"title": "Uploaded Resume"},
            )
            assert upload_resp.status_code == 200
            uploaded = upload_resp.json()
            assert uploaded["source_format"] == "pdf"
            assert uploaded["source_filename"] == "owner-resume.pdf"
            assert "LangGraph" in uploaded["content_markdown"]

            # Reject corrupt PDF with RFC 9457 422
            bad_pdf = await client.post(
                "/api/v1/cv/master/upload-pdf",
                files={"file": ("bad.pdf", b"not-a-pdf", "application/pdf")},
            )
            assert bad_pdf.status_code == 422
            assert bad_pdf.json()["code"] == "CV_PDF_EXTRACTION_ERROR"

            # Save Markdown update via PUT
            put_resp = await client.put(
                "/api/v1/cv/master",
                json={
                    "title": "Master CV 2026",
                    "content_markdown": "# Summary\nBuilt Python LangGraph RAG platforms.\n",
                    "source_format": "markdown",
                },
            )
            assert put_resp.status_code == 200
            saved_master = put_resp.json()
            assert saved_master["title"] == "Master CV 2026"
            assert saved_master["source_format"] == "markdown"

            # Persist Tailored CV via service & inspect HTTP endpoints
            job_id = uuid4()
            tailored = await app.state.container.cv_service.save_tailored_cv(
                actor=app.state.container.owner_auth._build_actor(  # noqa: SLF001
                    auth_mode="cookie",
                )
                if hasattr(app.state.container.owner_auth, "_build_actor")
                else _owner_actor(app),
                job_posting_id=job_id,
                job_title="Senior AI Engineer",
                company="Acme AI",
                tailored_markdown="# Tailored\n- Built Python LangGraph RAG platforms.",
                diffs=[
                    TailoredCvDiffItem(
                        section="Summary",
                        change_type="emphasized",
                        before="General summary",
                        after="Focused Python LangGraph RAG summary",
                        rationale="Aligned to JD",
                        grounded_in="master_cv",
                    )
                ],
                match_summary={"overall_score": 90, "matched_requirements": [], "gaps": []},
            )

            list_resp = await client.get(f"/api/v1/cv/tailored?job_posting_id={job_id}")
            assert list_resp.status_code == 200
            items = list_resp.json()["items"]
            assert len(items) == 1
            assert items[0]["id"] == str(tailored.id)

            detail_resp = await client.get(f"/api/v1/cv/tailored/{tailored.id}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["diffs"][0]["grounded_in"] == "master_cv"

            del_tailored = await client.delete(f"/api/v1/cv/tailored/{tailored.id}")
            assert del_tailored.status_code == 204

            del_master = await client.delete("/api/v1/cv/master")
            assert del_master.status_code == 204


def _owner_actor(app: FastAPI):  # type: ignore[no-untyped-def]
    from app.core.actor import ActorContext

    return ActorContext(
        user_id=DEFAULT_TEST_OWNER_ID,
        email=app.state.container.settings.owner_email,
        auth_mode="cookie",
    )
