import { ShieldAlert, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

interface EmailDisconnectModalProps {
  isOpen: boolean;
  gmailAddress: string | null;
  isSubmitting: boolean;
  onConfirm: (purgeData: boolean) => Promise<void>;
  onClose: () => void;
}

export function EmailDisconnectModal({
  isOpen,
  gmailAddress,
  isSubmitting,
  onConfirm,
  onClose,
}: EmailDisconnectModalProps) {
  const [purgeData, setPurgeData] = useState(false);
  const cancelButtonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!isOpen) {
      setPurgeData(false);
      return;
    }
    cancelButtonRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, isSubmitting, onClose]);

  if (!isOpen) {
    return null;
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ backgroundColor: "rgba(18, 18, 16, 0.68)" }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="disconnect-gmail-title"
        className="w-full max-w-md rounded-xl border p-6 space-y-4"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-strong)",
          color: "var(--ink-primary)",
        }}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <ShieldAlert size={18} aria-hidden="true" style={{ color: "var(--danger)" }} />
            <h2 id="disconnect-gmail-title" className="font-editorial text-[20px] font-medium m-0">
              Disconnect Gmail
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            aria-label="Close disconnect dialog"
            className="p-1 rounded hover:opacity-80"
            style={{ color: "var(--ink-muted)" }}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
          {gmailAddress ? (
            <>
              OmniBrief will revoke and delete stored OAuth tokens for{" "}
              <span className="font-mono-tech">{gmailAddress}</span> immediately.
            </>
          ) : (
            "OmniBrief will revoke and delete stored Gmail OAuth tokens immediately."
          )}{" "}
          Your synced local emails, triage classifications, and corrections are kept by default.
        </p>

        <label
          className="flex items-start gap-2.5 p-3 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-elevated)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <input
            type="checkbox"
            checked={purgeData}
            onChange={(event) => setPurgeData(event.target.checked)}
            disabled={isSubmitting}
            className="mt-0.5"
          />
          <span>
            Also purge all synced local emails, triage results, and correction history from
            PostgreSQL.
          </span>
        </label>

        <div className="flex items-center justify-end gap-2.5 pt-2">
          <button
            ref={cancelButtonRef}
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            className="ob-btn ob-btn-secondary min-h-[38px] px-4 text-[13px]"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void onConfirm(purgeData)}
            disabled={isSubmitting}
            className="ob-btn min-h-[38px] px-4 text-[13px]"
            style={{
              backgroundColor: "var(--danger)",
              color: "#ffffff",
              border: "1px solid transparent",
            }}
          >
            {isSubmitting ? "Disconnecting..." : "Confirm disconnect"}
          </button>
        </div>
      </div>
    </div>
  );
}
