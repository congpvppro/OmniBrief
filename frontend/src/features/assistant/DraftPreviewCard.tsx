import { CheckCircle2, FileEdit, Loader2 } from "lucide-react";
import { useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import { applyEmailDraft } from "./api";
import type { DraftUpdatePreview, GmailDraftSnapshot } from "./types";

interface DraftPreviewCardProps {
  preview: DraftUpdatePreview;
  onApplied?: (snapshot: GmailDraftSnapshot) => void;
}

export function DraftPreviewCard({ preview, onApplied }: DraftPreviewCardProps) {
  const [applying, setApplying] = useState(false);
  const [appliedSnapshot, setAppliedSnapshot] = useState<GmailDraftSnapshot | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  async function handleApply() {
    if (applying || appliedSnapshot !== null) {
      return;
    }
    setApplying(true);
    setErrorMessage(null);
    try {
      const snapshot = await applyEmailDraft({
        draftId: preview.draft_id,
        expectedVersion: preview.base_version,
        toEmails: preview.to_emails,
        ccEmails: preview.cc_emails,
        bccEmails: preview.bcc_emails,
        subject: preview.proposed_subject,
        bodyText: preview.proposed_body,
        threadId: preview.thread_id,
      });
      setAppliedSnapshot(snapshot);
      onApplied?.(snapshot);
    } catch (err) {
      if (err instanceof ApiProblemError) {
        if (err.problem.code === "GMAIL_DRAFT_VERSION_CONFLICT") {
          setErrorMessage(
            `${err.problem.detail} (Conflict 409 — vui lòng tạo bản xem trước mới trước khi áp dụng).`,
          );
        } else {
          setErrorMessage(err.problem.detail);
        }
      } else {
        setErrorMessage(err instanceof Error ? err.message : "Failed to apply Gmail draft update.");
      }
    } finally {
      setApplying(false);
    }
  }

  return (
    <section
      data-testid="draft-preview-card"
      className="mt-3 rounded-lg border p-3.5 text-[13px]"
      style={{
        backgroundColor: "var(--bg-elevated)",
        borderColor: "var(--border-strong)",
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex items-center gap-2">
          <FileEdit size={15} aria-hidden="true" style={{ color: "var(--accent)" }} />
          <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
            Draft Update Preview
          </span>
          <span
            className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded"
            style={{
              backgroundColor: "var(--bg-surface)",
              color: "var(--ink-muted)",
            }}
          >
            draft:{preview.draft_id}
          </span>
          <span
            className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded"
            style={{
              backgroundColor: "var(--bg-surface)",
              color: "var(--ink-muted)",
            }}
          >
            v:{preview.base_version.slice(0, 12)}
          </span>
        </div>

        {appliedSnapshot ? (
          <span
            data-testid="draft-applied-badge"
            className="inline-flex items-center gap-1 font-mono-tech text-[11px] px-2 py-0.5 rounded font-medium"
            style={{
              backgroundColor: "var(--accent-soft)",
              color: "var(--accent)",
            }}
          >
            <CheckCircle2 size={12} aria-hidden="true" />
            Đã áp dụng (v:{appliedSnapshot.version_token.slice(0, 12)})
          </span>
        ) : (
          <button
            type="button"
            data-testid="draft-apply-btn"
            disabled={applying}
            onClick={() => void handleApply()}
            className="inline-flex items-center gap-1.5 px-3 py-1 rounded text-[12px] font-medium cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
            style={{
              backgroundColor: "var(--accent)",
              color: "#ffffff",
            }}
          >
            {applying && <Loader2 size={12} className="animate-spin" aria-hidden="true" />}
            {applying ? "Đang áp dụng..." : "Áp dụng"}
          </button>
        )}
      </div>

      <div className="mt-2.5 space-y-1 text-[12px]" style={{ color: "var(--ink-secondary)" }}>
        <div>
          <span className="font-mono-tech uppercase text-[10px]" style={{ color: "var(--ink-muted)" }}>
            To:{" "}
          </span>
          {preview.to_emails.join(", ") || "(none)"}
        </div>
        {preview.cc_emails.length > 0 && (
          <div>
            <span className="font-mono-tech uppercase text-[10px]" style={{ color: "var(--ink-muted)" }}>
              Cc:{" "}
            </span>
            {preview.cc_emails.join(", ")}
          </div>
        )}
        {preview.bcc_emails.length > 0 && (
          <div>
            <span className="font-mono-tech uppercase text-[10px]" style={{ color: "var(--ink-muted)" }}>
              Bcc:{" "}
            </span>
            {preview.bcc_emails.join(", ")}
          </div>
        )}
      </div>

      <div className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-2.5">
        <div
          className="rounded border p-2.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="font-mono-tech text-[10px] uppercase mb-1" style={{ color: "var(--ink-muted)" }}>
            Before
          </div>
          <div className="text-[12px] font-medium mb-1" style={{ color: "var(--ink-secondary)" }}>
            {preview.current_subject || "(empty subject)"}
          </div>
          <pre
            className="text-[12px] whitespace-pre-wrap break-words font-sans"
            style={{ color: "var(--ink-muted)" }}
          >
            {preview.current_body || "(empty body)"}
          </pre>
        </div>

        <div
          className="rounded border p-2.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--accent)",
          }}
        >
          <div className="font-mono-tech text-[10px] uppercase mb-1" style={{ color: "var(--accent)" }}>
            Proposed
          </div>
          <div className="text-[12px] font-semibold mb-1" style={{ color: "var(--ink-primary)" }}>
            {preview.proposed_subject || "(empty subject)"}
          </div>
          <pre
            className="text-[12px] whitespace-pre-wrap break-words font-sans"
            style={{ color: "var(--ink-primary)" }}
          >
            {preview.proposed_body}
          </pre>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          data-testid="draft-apply-error"
          className="mt-2.5 rounded border px-2.5 py-2 text-[12px]"
          style={{
            backgroundColor: "var(--danger-soft)",
            borderColor: "var(--danger)",
            color: "var(--ink-primary)",
          }}
        >
          {errorMessage}
        </div>
      )}
    </section>
  );
}
