import { AlertTriangle, Check, Loader2, Mail, ShieldAlert, Trash2, X } from "lucide-react";
import type { ApprovalStatus, PendingApproval } from "./types";

interface ApprovalRequestCardProps {
  approval: PendingApproval;
  submitting: boolean;
  onDecide: (approvalId: string, decision: "approve" | "reject", expectedArgsHash: string) => void;
}

function statusBadgeStyle(status: ApprovalStatus): { backgroundColor: string; color: string } {
  switch (status) {
    case "executed":
    case "approved":
      return { backgroundColor: "var(--accent-soft)", color: "var(--accent)" };
    case "rejected":
    case "failed":
    case "expired":
      return { backgroundColor: "var(--danger-soft)", color: "var(--ink-primary)" };
    default:
      return { backgroundColor: "var(--bg-surface)", color: "var(--ink-primary)" };
  }
}

export function ApprovalRequestCard({
  approval,
  submitting,
  onDecide,
}: ApprovalRequestCardProps) {
  const isPending = approval.status === "pending";
  const isDelete = approval.tool_name === "delete_email";
  const preview = approval.preview ?? {};
  const recipients = Array.isArray(preview.to_emails) ? preview.to_emails : [];
  const ccRecipients = Array.isArray(preview.cc_emails) ? preview.cc_emails : [];
  const bccRecipients = Array.isArray(preview.bcc_emails) ? preview.bcc_emails : [];
  const attachments = Array.isArray(preview.attachments) ? preview.attachments : [];

  return (
    <section
      data-testid="approval-request-card"
      data-approval-id={approval.id}
      data-approval-tool={approval.tool_name}
      data-approval-status={approval.status}
      className="rounded-lg border p-3.5 text-[13px]"
      style={{
        backgroundColor: "var(--bg-elevated)",
        borderColor: isPending ? "var(--accent)" : "var(--border-hairline)",
      }}
    >
      <div
        className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <div className="flex items-center gap-2">
          {isDelete ? (
            <Trash2 size={15} aria-hidden="true" style={{ color: "var(--danger)" }} />
          ) : (
            <Mail size={15} aria-hidden="true" style={{ color: "var(--accent)" }} />
          )}
          <span className="font-semibold" style={{ color: "var(--ink-primary)" }}>
            Approval Request:{" "}
            {typeof preview.action_label === "string" && preview.action_label
              ? preview.action_label
              : isDelete
                ? "Move Email to Gmail Trash"
                : "Send Email"}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <span
            data-testid="approval-status-badge"
            className="font-mono-tech text-[11px] uppercase px-2 py-0.5 rounded font-medium"
            style={statusBadgeStyle(approval.status)}
          >
            {approval.status}
          </span>
          <span className="font-mono-tech text-[10px]" style={{ color: "var(--ink-muted)" }}>
            hash:{approval.args_hash.slice(0, 10)}
          </span>
        </div>
      </div>

      {isDelete ? (
        <div className="mt-2.5 space-y-1.5 text-[12px]" style={{ color: "var(--ink-secondary)" }}>
          <div
            data-testid="trash-only-notice"
            className="flex items-center gap-1.5 rounded border px-2.5 py-1.5"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          >
            <ShieldAlert size={13} aria-hidden="true" style={{ color: "var(--accent)" }} />
            <span>
              Chỉ chuyển vào <strong>Gmail Trash</strong> (khôi phục trong 30 ngày; cấm xóa vĩnh viễn).
            </span>
          </div>
          {typeof preview.from_email === "string" && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                From:{" "}
              </span>
              {typeof preview.from_name === "string" && preview.from_name
                ? `${preview.from_name} <${preview.from_email}>`
                : preview.from_email}
            </div>
          )}
          {typeof preview.subject === "string" && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                Subject:{" "}
              </span>
              <span className="font-medium" style={{ color: "var(--ink-primary)" }}>
                {preview.subject}
              </span>
            </div>
          )}
          {typeof preview.gmail_message_id === "string" && (
            <div className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
              gmail_id: {preview.gmail_message_id}
            </div>
          )}
          {typeof preview.reason === "string" && preview.reason && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                Reason:{" "}
              </span>
              {preview.reason}
            </div>
          )}
        </div>
      ) : (
        <div className="mt-2.5 space-y-1.5 text-[12px]" style={{ color: "var(--ink-secondary)" }}>
          <div>
            <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
              To:{" "}
            </span>
            {recipients.join(", ") || "(none)"}
          </div>
          {ccRecipients.length > 0 && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                Cc:{" "}
              </span>
              {ccRecipients.join(", ")}
            </div>
          )}
          {bccRecipients.length > 0 && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                Bcc:{" "}
              </span>
              {bccRecipients.join(", ")}
            </div>
          )}
          <div>
            <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
              Subject:{" "}
            </span>
            <span className="font-medium" style={{ color: "var(--ink-primary)" }}>
              {typeof preview.subject === "string" && preview.subject
                ? preview.subject
                : "(no subject)"}
            </span>
          </div>
          {typeof preview.draft_id === "string" && preview.draft_id && (
            <div className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
              draft_id: {preview.draft_id}{" "}
              {approval.target_version ? `(v:${approval.target_version.slice(0, 12)})` : ""}
            </div>
          )}
          {attachments.length > 0 && (
            <div>
              <span className="font-mono-tech text-[10px] uppercase" style={{ color: "var(--ink-muted)" }}>
                Attachments:{" "}
              </span>
              {attachments.join(", ")}
            </div>
          )}
          {typeof preview.body_preview === "string" && preview.body_preview && (
            <pre
              className="mt-1.5 rounded border p-2 text-[12px] whitespace-pre-wrap break-words font-sans"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-primary)",
              }}
            >
              {preview.body_preview}
            </pre>
          )}
        </div>
      )}

      {approval.error_detail && (
        <div
          role="alert"
          data-testid="approval-error-detail"
          className="mt-2.5 flex items-start gap-1.5 rounded border px-2.5 py-1.5 text-[12px]"
          style={{
            backgroundColor: "var(--danger-soft)",
            borderColor: "var(--danger)",
            color: "var(--ink-primary)",
          }}
        >
          <AlertTriangle size={13} className="shrink-0 mt-0.5" aria-hidden="true" />
          <span>{approval.error_detail}</span>
        </div>
      )}

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <span className="font-mono-tech text-[10px]" style={{ color: "var(--ink-muted)" }}>
          Expires: {approval.expires_at}
        </span>

        {isPending && (
          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="approval-reject-btn"
              disabled={submitting}
              onClick={() => onDecide(approval.id, "reject", approval.args_hash)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded border text-[12px] font-medium cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-strong)",
                color: "var(--ink-primary)",
              }}
            >
              <X size={13} aria-hidden="true" />
              Từ chối
            </button>
            <button
              type="button"
              data-testid="approval-approve-btn"
              disabled={submitting}
              onClick={() => onDecide(approval.id, "approve", approval.args_hash)}
              className="inline-flex items-center gap-1 px-3 py-1 rounded text-[12px] font-medium cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
              style={{
                backgroundColor: "var(--accent)",
                color: "#ffffff",
              }}
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" aria-hidden="true" />
              ) : (
                <Check size={13} aria-hidden="true" />
              )}
              {submitting ? "Đang xử lý..." : "Duyệt"}
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

