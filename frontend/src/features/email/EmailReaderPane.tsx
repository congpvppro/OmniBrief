import { Check, ExternalLink, Reply, RotateCcw, X } from "lucide-react";
import type { EmailDetail, EmailItem, EmailTray } from "./types";
import { EMAIL_TRAY_LABELS } from "./types";

interface EmailReaderPaneProps {
  email: EmailItem | null;
  detail: EmailDetail | null;
  isLoadingDetail: boolean;
  detailError: string | null;
  isMutating: boolean;
  onRetryDetail: () => void;
  onCorrectTray: (emailId: string, tray: EmailTray) => void;
  onToggleHandled: (emailId: string, handled: boolean) => void;
  onClose: () => void;
}

const TRAY_OPTIONS: readonly EmailTray[] = [
  "needs_reply",
  "updates",
  "promotional",
  "sales",
  "spam",
];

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

function getTopTwoTrayProbs(
  trayProbs: Record<string, number> | null,
): Array<{ tray: string; pct: number }> {
  if (!trayProbs) {
    return [];
  }
  return Object.entries(trayProbs)
    .filter(([, prob]) => Number.isFinite(prob))
    .sort((a, b) => b[1] - a[1])
    .slice(0, 2)
    .map(([tray, prob]) => ({
      tray,
      pct: Math.round(prob * 100),
    }));
}

export function EmailReaderPane({
  email,
  detail,
  isLoadingDetail,
  detailError,
  isMutating,
  onRetryDetail,
  onCorrectTray,
  onToggleHandled,
  onClose,
}: EmailReaderPaneProps) {
  const paneVisibility = email ? "flex" : "hidden lg:flex";
  const active = detail ?? email;
  const topProbs = active ? getTopTwoTrayProbs(active.tray_probs) : [];
  const isUrgent = active !== null && active.urgency !== null && active.urgency >= 4;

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
              Select an email or press j / ↓ to inspect its sanitized plain-text message body.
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

            {(active.tray ||
              active.topic ||
              active.urgency !== null ||
              active.is_personal !== null ||
              active.low_confidence ||
              active.is_reply_to_me ||
              active.has_unsubscribe ||
              topProbs.length > 0) && (
              <div className="flex flex-wrap items-center gap-1.5 pt-1">
                {active.topic && (
                  <span
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    {active.topic}
                  </span>
                )}
                {active.urgency !== null && (
                  <span
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: isUrgent ? "var(--danger-soft)" : "var(--bg-canvas)",
                      borderColor: isUrgent ? "var(--danger)" : "var(--border-hairline)",
                      color: isUrgent ? "var(--danger)" : "var(--ink-muted)",
                    }}
                  >
                    U{active.urgency}
                  </span>
                )}
                {active.is_personal !== null && (
                  <span
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    {active.is_personal >= 0.5 ? "Human" : "Automated"}
                  </span>
                )}
                {active.low_confidence && (
                  <span
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--danger-soft)",
                      borderColor: "var(--danger)",
                      color: "var(--danger)",
                    }}
                  >
                    Low confidence
                  </span>
                )}
                {topProbs.map(({ tray, pct }) => (
                  <span
                    key={tray}
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--bg-elevated)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-muted)",
                    }}
                  >
                    {tray} {pct}%
                  </span>
                ))}
                {active.corrected_tray &&
                  active.predicted_tray &&
                  active.corrected_tray !== active.predicted_tray && (
                    <span
                      className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                      style={{
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent)",
                        color: "var(--accent)",
                      }}
                    >
                      Corrected from {active.predicted_tray}
                    </span>
                  )}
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
            className="flex flex-wrap items-center gap-2.5 pt-3 border-t"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <div className="flex items-center gap-2">
              <label
                htmlFor="move-to-tray-select"
                className="font-mono-tech text-[12px]"
                style={{ color: "var(--ink-muted)" }}
              >
                Move to Tray
              </label>
              <select
                id="move-to-tray-select"
                aria-label="Move to Tray"
                value={active.tray ?? ""}
                disabled={isMutating}
                onChange={(event) => {
                  const nextTray = event.target.value as EmailTray;
                  if (nextTray) {
                    onCorrectTray(active.id, nextTray);
                  }
                }}
                className="min-h-[36px] px-2.5 rounded-md border text-[13px] cursor-pointer"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              >
                {!active.tray && (
                  <option value="" disabled>
                    Select tray...
                  </option>
                )}
                {TRAY_OPTIONS.map((tray) => (
                  <option key={tray} value={tray}>
                    {EMAIL_TRAY_LABELS[tray]}
                  </option>
                ))}
              </select>
            </div>

            <button
              type="button"
              disabled={isMutating}
              title="Toggle Done / Undo (e)"
              onClick={() => onToggleHandled(active.id, !active.is_handled)}
              className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px]"
            >
              {active.is_handled ? (
                <>
                  <RotateCcw size={14} aria-hidden="true" />
                  <span>Undo</span>
                </>
              ) : (
                <>
                  <Check size={14} aria-hidden="true" />
                  <span>Done</span>
                </>
              )}
            </button>

            <a
              href={buildGmailThreadUrl(active.thread_id)}
              target="_blank"
              rel="noopener noreferrer"
              title="Open in Gmail (o)"
              className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px] inline-flex"
            >
              <span>Open in Gmail</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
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
        </article>
      )}
    </aside>
  );
}
