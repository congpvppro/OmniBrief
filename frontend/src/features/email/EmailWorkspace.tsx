import { AlertTriangle, CheckCircle2, Lock, Mail, RefreshCw, Unplug } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { EmailDisconnectModal } from "./EmailDisconnectModal";
import type { EmailConnection } from "./types";
import { useEmailConnection } from "./useEmailConnection";

interface EmailWorkspaceProps {
  errorMessage?: string | null;
}

function getStatusBadge(connection: EmailConnection | null): {
  label: string;
  bg: string;
  border: string;
  color: string;
} {
  if (connection?.status === "connected") {
    return {
      label: "Connected",
      bg: "var(--accent-soft)",
      border: "var(--accent)",
      color: "var(--accent)",
    };
  }
  if (connection?.status === "needs_reauth") {
    return {
      label: "Reconnect required",
      bg: "var(--danger-soft)",
      border: "var(--danger)",
      color: "var(--danger)",
    };
  }
  return {
    label: "Not connected",
    bg: "var(--bg-surface)",
    border: "var(--border-hairline)",
    color: "var(--ink-muted)",
  };
}

export function EmailWorkspace({ errorMessage = null }: EmailWorkspaceProps) {
  const {
    connection,
    isLoading,
    isSubmitting,
    errorMessage: connectionError,
    reload,
    connectGmail,
    disconnect,
  } = useEmailConnection();
  const [isDisconnectOpen, setDisconnectOpen] = useState(false);
  const disconnectTriggerRef = useRef<HTMLButtonElement | null>(null);

  const handleCloseDisconnect = useCallback(() => {
    setDisconnectOpen(false);
    disconnectTriggerRef.current?.focus();
  }, []);

  const handleConfirmDisconnect = useCallback(
    async (purgeData: boolean) => {
      const ok = await disconnect(purgeData);
      if (ok) {
        setDisconnectOpen(false);
      }
    },
    [disconnect],
  );

  const badge = getStatusBadge(connection);
  const combinedError = connectionError ?? errorMessage;
  const oauthConfigured = connection?.oauth_configured ?? true;

  return (
    <main id="main-content" className="flex flex-col min-w-0 lg:col-span-2">
      <header
        className="flex flex-wrap items-center justify-between gap-4 px-6 py-4 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-[20px] font-semibold tracking-tight m-0">Emails</h1>
            <span
              className="font-mono-tech text-[13px] px-2.5 py-0.5 rounded-md border"
              style={{
                backgroundColor: badge.bg,
                borderColor: badge.border,
                color: badge.color,
              }}
            >
              {badge.label}
            </span>
          </div>
          <p className="font-mono-tech text-[13px] mt-1" style={{ color: "var(--ink-muted)" }}>
            {connection?.gmail_address
              ? `${connection.gmail_address} · Strictly read-only (gmail.readonly)`
              : "Read-only Gmail OAuth 2.0 connection"}
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          {(connection?.status === "connected" || connection?.status === "needs_reauth") && (
            <button
              ref={disconnectTriggerRef}
              type="button"
              onClick={() => setDisconnectOpen(true)}
              disabled={isSubmitting}
              className="ob-btn ob-btn-secondary"
            >
              <Unplug size={15} aria-hidden="true" />
              <span>Disconnect Gmail</span>
            </button>
          )}
        </div>
      </header>

      {connection?.status === "needs_reauth" && (
        <div className="px-6 pt-4">
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 p-4 rounded-md border text-[13px] leading-relaxed"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger)",
              color: "var(--ink-primary)",
            }}
          >
            <div className="flex items-start gap-2.5">
              <AlertTriangle
                size={17}
                aria-hidden="true"
                className="shrink-0 mt-0.5"
                style={{ color: "var(--danger)" }}
              />
              <div>
                <p className="font-medium m-0" style={{ color: "var(--danger)" }}>
                  {connection.last_error ??
                    "Gmail authorization expired or was revoked. Reconnect Gmail to resume sync."}
                </p>
                <p className="m-0 mt-1" style={{ color: "var(--ink-secondary)" }}>
                  All synced local emails, triage classifications, and corrections remain preserved.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => void connectGmail()}
              disabled={isSubmitting || !oauthConfigured}
              className="ob-btn ob-btn-primary min-h-[36px] px-3.5 text-[13px]"
            >
              <RefreshCw size={14} aria-hidden="true" />
              <span>{isSubmitting ? "Redirecting..." : "Reconnect Gmail"}</span>
            </button>
          </div>
        </div>
      )}

      {combinedError && (
        <div className="px-6 pt-4">
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger)",
              color: "var(--danger)",
            }}
          >
            <span>{combinedError}</span>
            <button
              type="button"
              onClick={() => void reload()}
              disabled={isLoading || isSubmitting}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
            >
              Retry
            </button>
          </div>
        </div>
      )}

      <section
        aria-label="Gmail connection and triage workspace"
        className="flex-1 flex items-center justify-center p-6"
      >
        {isLoading ? (
          <p
            className="font-mono-tech text-[13px]"
            role="status"
            style={{ color: "var(--ink-muted)" }}
          >
            Loading Gmail connection...
          </p>
        ) : connection?.status === "connected" ? (
          <div
            className="max-w-lg w-full p-6 rounded-lg border space-y-4"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="flex items-center gap-2.5">
              <CheckCircle2 size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
              <h2 className="text-[17px] font-semibold m-0">Gmail connected</h2>
            </div>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
              Connected to{" "}
              <span className="font-mono-tech font-medium">
                {connection.gmail_address ?? "your Gmail account"}
              </span>{" "}
              with strictly read-only <span className="font-mono-tech">gmail.readonly</span> access.
              OmniBrief stores tokens encrypted at rest and never modifies, archives, or deletes
              messages in your Gmail inbox.
            </p>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <span
                className="inline-flex items-center gap-1.5 font-mono-tech text-[12px] px-2.5 py-1 rounded border"
                style={{
                  backgroundColor: "var(--bg-elevated)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-muted)",
                }}
              >
                <Lock size={12} aria-hidden="true" />
                <span>Scope: gmail.readonly</span>
              </span>
            </div>
          </div>
        ) : connection?.status === "needs_reauth" ? (
          <div
            className="max-w-lg w-full p-6 rounded-lg border space-y-3"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="flex items-center gap-2.5">
              <Mail size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
              <h2 className="text-[17px] font-semibold m-0">Local email history preserved</h2>
            </div>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
              Background Gmail sync is paused until you re-authorize read-only access for{" "}
              <span className="font-mono-tech font-medium">
                {connection.gmail_address ?? "your Gmail account"}
              </span>
              . Use <strong>Reconnect Gmail</strong> above to resume without losing any synced
              emails or triage history.
            </p>
          </div>
        ) : (
          <div
            className="max-w-lg w-full p-6 rounded-lg border space-y-4"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="flex items-center gap-2.5">
              <Mail size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
              <h2 className="text-[17px] font-semibold m-0">Connect your Gmail inbox</h2>
            </div>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
              Authorize OmniBrief with strictly read-only{" "}
              <span className="font-mono-tech">gmail.readonly</span> access via Google OAuth 2.0
              (PKCE). Your tokens are encrypted at rest, and OmniBrief never alters your live Gmail
              inbox.
            </p>
            {!oauthConfigured && (
              <p className="font-mono-tech text-[13px] m-0" style={{ color: "var(--danger)" }}>
                Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET on the backend to enable
                Gmail connection.
              </p>
            )}
            <div className="pt-1">
              <button
                type="button"
                onClick={() => void connectGmail()}
                disabled={isSubmitting || !oauthConfigured}
                className="ob-btn ob-btn-primary"
              >
                <Mail size={15} aria-hidden="true" />
                <span>{isSubmitting ? "Redirecting..." : "Connect Gmail"}</span>
              </button>
            </div>
          </div>
        )}
      </section>

      <EmailDisconnectModal
        isOpen={isDisconnectOpen}
        gmailAddress={connection?.gmail_address ?? null}
        isSubmitting={isSubmitting}
        onConfirm={handleConfirmDisconnect}
        onClose={handleCloseDisconnect}
      />
    </main>
  );
}
