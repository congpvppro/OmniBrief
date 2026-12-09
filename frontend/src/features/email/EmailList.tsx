import { ExternalLink, Reply } from "lucide-react";
import { useEffect, useRef } from "react";
import type { EmailItem } from "./types";
import { buildGmailThreadUrl, formatUtcTimestamp } from "./utils";

interface EmailListProps {
  emails: EmailItem[];
  selectedEmailId: string | null;
  onSelectEmail: (emailId: string) => void;
  onDeselectEmail?: () => void;
}

export function EmailList({
  emails,
  selectedEmailId,
  onSelectEmail,
  onDeselectEmail,
}: EmailListProps) {
  const listRef = useRef<HTMLUListElement | null>(null);

  useEffect(() => {
    if (!selectedEmailId || !listRef.current) {
      return;
    }
    const buttons = Array.from(
      listRef.current.querySelectorAll<HTMLButtonElement>("button[data-email-row]"),
    );
    const selectedBtn = buttons.find((btn) => btn.dataset.emailId === selectedEmailId);
    if (!selectedBtn) {
      return;
    }
    selectedBtn.scrollIntoView?.({ block: "nearest" });
    if (
      document.activeElement instanceof HTMLButtonElement &&
      document.activeElement.hasAttribute("data-email-row") &&
      document.activeElement !== selectedBtn
    ) {
      selectedBtn.focus();
    }
  }, [selectedEmailId]);

  return (
    <ul ref={listRef} className="space-y-2.5 list-none p-0 m-0">
      {emails.map((email) => {
        const isSelected = email.id === selectedEmailId;
        const isUnread = !email.is_read;
        const isUrgent = email.urgency !== null && email.urgency >= 4;
        const senderLabel = email.from_name || email.from_email;
        const hasBadges = Boolean(
          email.tray ||
            email.topic ||
            email.urgency !== null ||
            email.is_personal !== null ||
            email.low_confidence ||
            email.is_reply_to_me ||
            email.has_unsubscribe,
        );

        return (
          <li
            key={email.id}
            className="ob-card-interactive rounded-xl border"
            style={{
              backgroundColor: isSelected ? "var(--bg-elevated)" : "var(--bg-surface)",
              borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
            }}
          >
            <div className="relative">
              <button
                type="button"
                data-email-row="true"
                data-email-id={email.id}
                aria-pressed={isSelected}
                onClick={() => {
                  if (isSelected && onDeselectEmail) {
                    onDeselectEmail();
                  } else {
                    onSelectEmail(email.id);
                  }
                }}
                className={`w-full text-left p-4 ${hasBadges ? "pb-4" : "pb-11"} rounded-xl cursor-pointer`}
              >
                <div className="flex items-center justify-between gap-3 mb-1.5">
                  <div className="flex items-center gap-2 min-w-0">
                    {isUrgent && (
                      <span
                        aria-label="Urgent"
                        title="Urgent"
                        data-testid="urgent-dot"
                        className="inline-block w-2 h-2 rounded-full shrink-0"
                        style={{ backgroundColor: "var(--danger)" }}
                      />
                    )}
                    {isUnread && (
                      <span
                        aria-label="Unread"
                        title="Unread"
                        className="inline-block w-2 h-2 rounded-full shrink-0"
                        style={{ backgroundColor: "var(--accent)" }}
                      />
                    )}
                    <span
                      className={`text-[13px] truncate ${isUnread ? "font-semibold" : "font-medium"}`}
                      style={{ color: "var(--ink-primary)" }}
                    >
                      {senderLabel}
                    </span>
                  </div>

                  <span
                    className="font-mono-tech text-[12px] shrink-0"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    {formatUtcTimestamp(email.received_at)}
                  </span>
                </div>

                <h2
                  className={`font-editorial text-[17px] leading-snug m-0 ${isUnread ? "font-medium" : "font-normal"}`}
                  style={{ color: "var(--ink-primary)" }}
                >
                  {email.subject || "(No subject)"}
                </h2>

                <p
                  className="text-[13px] leading-relaxed mt-1.5 mb-0 line-clamp-2"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  {email.snippet}
                </p>

                {hasBadges && (
                  <div className="flex flex-wrap items-center gap-1.5 mt-2.5 pr-20 min-h-[26px]">
                    {email.tray && (
                      <span
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }}
                      >
                        {email.tray}
                      </span>
                    )}
                    {email.topic && (
                      <span
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-secondary)",
                        }}
                      >
                        {email.topic}
                      </span>
                    )}
                    {email.urgency !== null && (
                      <span
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: isUrgent ? "var(--danger-soft)" : "var(--bg-canvas)",
                          borderColor: isUrgent ? "var(--danger)" : "var(--border-hairline)",
                          color: isUrgent ? "var(--danger)" : "var(--ink-muted)",
                        }}
                      >
                        U{email.urgency}
                      </span>
                    )}
                    {email.is_personal !== null && (
                      <span
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-muted)",
                        }}
                      >
                        {email.is_personal >= 0.5 ? "Human" : "Automated"}
                      </span>
                    )}
                    {email.low_confidence && (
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
                    {email.is_reply_to_me && (
                      <span
                        className="inline-flex items-center gap-1 font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }}
                      >
                        <Reply size={12} aria-hidden="true" />
                        <span>Replied thread</span>
                      </span>
                    )}
                    {email.has_unsubscribe && (
                      <span
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-muted)",
                        }}
                      >
                        Unsubscribe header
                      </span>
                    )}
                  </div>
                )}
              </button>

              <a
                href={buildGmailThreadUrl(email.thread_id)}
                target="_blank"
                rel="noopener noreferrer"
                aria-label={`Open thread in Gmail: ${email.subject || "email"}`}
                title="Open thread in Gmail"
                onClick={(event) => event.stopPropagation()}
                className="absolute right-3 bottom-3 inline-flex items-center gap-1 font-mono-tech text-[12px] px-2 py-1 rounded border transition-colors hover:opacity-80"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-muted)",
                }}
              >
                <span>Gmail</span>
                <ExternalLink size={11} aria-hidden="true" />
              </a>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
