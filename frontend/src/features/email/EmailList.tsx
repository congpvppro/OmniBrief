import { Reply } from "lucide-react";
import type { KeyboardEvent } from "react";
import type { EmailItem } from "./types";

interface EmailListProps {
  emails: EmailItem[];
  selectedEmailId: string | null;
  onSelectEmail: (emailId: string) => void;
}

function formatReceivedTimestamp(isoString: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  return parsed.toISOString().slice(0, 16).replace("T", " ") + " UTC";
}

export function EmailList({ emails, selectedEmailId, onSelectEmail }: EmailListProps) {
  function handleKeyNavigation(event: KeyboardEvent<HTMLButtonElement>, index: number): void {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    event.preventDefault();
    const nextIndex =
      event.key === "ArrowDown"
        ? Math.min(index + 1, emails.length - 1)
        : Math.max(index - 1, 0);
    const nextEmail = emails[nextIndex];
    if (nextEmail) {
      onSelectEmail(nextEmail.id);
      const list = event.currentTarget.closest("ul");
      const buttons = list?.querySelectorAll<HTMLButtonElement>("button[data-email-row]");
      buttons?.[nextIndex]?.focus();
    }
  }

  return (
    <ul className="space-y-2.5 list-none p-0 m-0">
      {emails.map((email, index) => {
        const isSelected = email.id === selectedEmailId;
        const isUnread = email.gmail_is_unread && !email.is_read;
        const senderLabel = email.from_name || email.from_email;

        return (
          <li key={email.id}>
            <button
              type="button"
              data-email-row="true"
              aria-pressed={isSelected}
              onClick={() => onSelectEmail(email.id)}
              onKeyDown={(event) => handleKeyNavigation(event, index)}
              className="w-full text-left p-4 rounded-lg border transition-colors cursor-pointer"
              style={{
                backgroundColor: isSelected ? "var(--bg-elevated)" : "var(--bg-surface)",
                borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-3 mb-1.5">
                <div className="flex items-center gap-2 min-w-0">
                  {isUnread && (
                    <span
                      aria-label="Unread"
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
                  {formatReceivedTimestamp(email.received_at)}
                </span>
              </div>

              <h2
                className={`text-[15px] leading-snug m-0 ${isUnread ? "font-semibold" : "font-medium"}`}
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

              {(email.tray ||
                email.topic ||
                email.urgency !== null ||
                email.is_personal !== null ||
                email.low_confidence ||
                email.is_reply_to_me ||
                email.has_unsubscribe) && (
                <div className="flex flex-wrap items-center gap-1.5 mt-2.5">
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
                        backgroundColor:
                          email.urgency >= 4 ? "var(--danger-soft)" : "var(--bg-canvas)",
                        borderColor:
                          email.urgency >= 4 ? "var(--danger)" : "var(--border-hairline)",
                        color: email.urgency >= 4 ? "var(--danger)" : "var(--ink-muted)",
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
                      {email.is_personal >= 0.6 ? "Human" : "Automated"}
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
          </li>
        );
      })}
    </ul>
  );
}
