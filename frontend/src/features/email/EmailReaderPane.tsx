import { ExternalLink, Reply, X } from "lucide-react";
import type { EmailDetail, EmailItem } from "./types";

interface EmailReaderPaneProps {
  email: EmailItem | null;
  detail: EmailDetail | null;
  isLoadingDetail: boolean;
  detailError: string | null;
  onRetryDetail: () => void;
  onClose: () => void;
}

function buildGmailThreadUrl(threadId: string): string {
  return `https://mail.google.com/mail/u/0/#inbox/${encodeURIComponent(threadId)}`;
}

function formatDateTime(isoString: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  return parsed.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

export function EmailReaderPane({
  email,
  detail,
  isLoadingDetail,
  detailError,
  onRetryDetail,
  onClose,
}: EmailReaderPaneProps) {
  const paneVisibility = email ? "flex" : "hidden lg:flex";
  const active = detail ?? email;

  return (
    <aside
      aria-label="Email Reader"
      className={`${paneVisibility} flex-col border-t lg:border-t-0 lg:border-l p-6 overflow-y-auto`}
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      <div
        className="flex items-center justify-between pb-4 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <p
          className="font-mono-tech text-[13px] font-medium m-0"
          style={{ color: "var(--ink-muted)" }}
        >
          Email Reader
        </p>
        {email && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close email reader"
            className="ob-btn ob-btn-secondary lg:hidden min-h-[36px] px-2.5 text-[13px]"
          >
            <X size={14} aria-hidden="true" />
            <span>Close</span>
          </button>
        )}
      </div>

      {active === null ? (
        <div className="flex-1 flex items-center justify-center">
          <div className="max-w-[42ch] space-y-2">
            <h2 className="text-[16px] font-medium m-0">Nothing selected</h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
              Select an email to inspect its sanitized plain-text message body.
            </p>
          </div>
        </div>
      ) : (
        <article className="py-5 space-y-5 max-w-[65ch]">
          <div className="space-y-2">
            <div
              className="flex flex-wrap items-center gap-2 font-mono-tech text-[13px]"
              style={{ color: "var(--ink-muted)" }}
            >
              <span>
                {active.from_name
                  ? `${active.from_name} <${active.from_email}>`
                  : active.from_email}
              </span>
              <span aria-hidden="true">·</span>
              <span>{formatDateTime(active.received_at)}</span>
            </div>

            <h2 className="text-[19px] font-semibold leading-snug m-0">
              {active.subject || "(No subject)"}
            </h2>

            {(active.is_reply_to_me || active.has_unsubscribe) && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                {active.is_reply_to_me && (
                  <span
                    className="inline-flex items-center gap-1.5 font-mono-tech text-[12px] px-2.5 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--accent-soft)",
                      borderColor: "var(--accent)",
                      color: "var(--accent)",
                    }}
                  >
                    <Reply size={12} aria-hidden="true" />
                    <span>You replied in this thread</span>
                  </span>
                )}
                {active.has_unsubscribe && (
                  <span
                    className="font-mono-tech text-[12px] px-2.5 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-muted)",
                    }}
                  >
                    Bulk / List-Unsubscribe
                  </span>
                )}
              </div>
            )}
          </div>

          <div
            className="pt-4 border-t space-y-3"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            {isLoadingDetail ? (
              <p
                role="status"
                className="font-mono-tech text-[13px] m-0"
                style={{ color: "var(--ink-muted)" }}
              >
                Loading plain-text body...
              </p>
            ) : detailError ? (
              <div
                role="alert"
                className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
                style={{
                  backgroundColor: "var(--danger-soft)",
                  borderColor: "var(--danger)",
                  color: "var(--danger)",
                }}
              >
                <span>{detailError}</span>
                <button
                  type="button"
                  onClick={onRetryDetail}
                  className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                >
                  Retry
                </button>
              </div>
            ) : (
              <div
                data-testid="email-reader-body"
                className="p-4 rounded-md border text-[14px] leading-relaxed whitespace-pre-wrap break-words"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              >
                {detail?.body_clean || active.snippet || "No plain-text content available."}
              </div>
            )}
          </div>

          <div className="pt-2">
            <a
              href={buildGmailThreadUrl(active.thread_id)}
              target="_blank"
              rel="noopener noreferrer"
              className="ob-btn ob-btn-secondary inline-flex"
            >
              <span>Open in Gmail</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
          </div>
        </article>
      )}
    </aside>
  );
}
