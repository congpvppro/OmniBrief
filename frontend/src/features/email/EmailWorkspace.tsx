import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Download,
  History,
  Lock,
  Mail,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Unplug,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ResizeHandle } from "../../shared/layout/ResizeHandle";
import { useElementWidth, useResizableWidth } from "../../shared/layout/useResizableWidth";
import { EmailDisconnectModal } from "./EmailDisconnectModal";
import { EmailFilterBar } from "./EmailFilterBar";
import { EmailList } from "./EmailList";
import { EmailReaderPane } from "./EmailReaderPane";
import type { EmailConnection, EmailSyncRun } from "./types";
import { EMAIL_TRAY_LABELS } from "./types";
import { useEmailConnection } from "./useEmailConnection";
import { useEmailInbox } from "./useEmailInbox";
import { buildGmailThreadUrl, formatUtcTimestamp } from "./utils";

interface EmailWorkspaceProps {
  errorMessage?: string | null;
}

function isProtectedInteractiveElement(element: EventTarget | null): boolean {
  if (!(element instanceof HTMLElement)) {
    return false;
  }
  const tagName = element.tagName.toLowerCase();
  if (tagName === "input" || tagName === "textarea" || tagName === "select") {
    return true;
  }
  if (element.isContentEditable) {
    return true;
  }
  return (
    element.closest(
      '[contenteditable="true"], [contenteditable=""], [contenteditable="plaintext-only"], [role="dialog"], [role="alertdialog"], [aria-modal="true"], [role="menu"], [role="listbox"], [aria-haspopup][aria-expanded="true"]',
    ) !== null
  );
}

function isShortcutBlocked(target: EventTarget | null, isDisconnectOpen: boolean): boolean {
  if (isDisconnectOpen) {
    return true;
  }
  if (
    document.querySelector('[role="dialog"], [role="alertdialog"], [aria-modal="true"]') !== null
  ) {
    return true;
  }
  return (
    isProtectedInteractiveElement(target) || isProtectedInteractiveElement(document.activeElement)
  );
}

function getStatusBadge(connection: EmailConnection | null): {
  label: string;
  bg: string;
  border: string;
  color: string;
} {
  if (connection?.status === "connected") {
    return {
      label: "Gmail connected",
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

function formatSyncSummary(
  latestRun: EmailSyncRun | null,
  isSyncing: boolean,
  totalEmails: number,
): string {
  if (isSyncing) {
    if (latestRun && latestRun.total_count > 0) {
      return `Syncing Gmail (${latestRun.phase}) · ${latestRun.fetched_count}/${latestRun.total_count} fetched...`;
    }
    return "Syncing Gmail...";
  }
  if (!latestRun) {
    return totalEmails > 0 ? `${totalEmails} synced emails` : "Ready to sync";
  }
  if (latestRun.status === "failed") {
    return `Last sync failed (${latestRun.error_summary ?? "error"})`;
  }
  return `Synced · ${latestRun.fetched_count} fetched (${totalEmails} total)`;
}

export function EmailWorkspace({ errorMessage = null }: EmailWorkspaceProps) {
  const {
    connection,
    isLoading,
    isSubmitting,
    errorMessage: connectionError,
    reload,
    connectGmail,
    upgradeGmailWrite,
    disconnect,
  } = useEmailConnection();

  const {
    emails,
    total,
    limit,
    offset,
    setOffset,
    activeTab,
    setActiveTab,
    activeTopic,
    setActiveTopic,
    searchQuery,
    setSearchQuery,
    resetFilters,
    latestRun,
    stats,
    isSyncing,
    isTriaging,
    isStartingTriage,
    isLoadingList,
    isMutating,
    syncNotice,
    undoToast,
    dismissUndoToast,
    listError,
    selectedEmailId,
    selectedEmail,
    selectedDetail,
    isLoadingDetail,
    detailError,
    selectEmail,
    retryDetail,
    triggerSync,
    startTriage,
    correctTray,
    toggleHandled,
    markAllTrayDone,
    undoLastHandled,
    reloadEmails,
  } = useEmailInbox({
    connectionStatus: connection?.status,
    onConnectionRefresh: reload,
  });

  const [isDisconnectOpen, setDisconnectOpen] = useState(false);
  const disconnectTriggerRef = useRef<HTMLButtonElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const stageWidth = useElementWidth(stageRef, 1040);
  const readerResize = useResizableWidth({
    storageKey: "omnibrief_pane_email_reader_width",
    defaultWidth: Math.round(stageWidth * 0.44),
    minWidth: 320,
    maxWidth: () => Math.max(320, Math.min(Math.floor(stageWidth * 0.65), Math.floor(stageWidth - 320))),
    direction: "left",
  });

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

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent): void {
      if (event.defaultPrevented || isShortcutBlocked(event.target, isDisconnectOpen)) {
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (event.key === "Escape") {
        if (selectedEmailId !== null) {
          event.preventDefault();
          selectEmail(null);
          return;
        }
        if (searchQuery.trim().length > 0) {
          event.preventDefault();
          setSearchQuery("");
        }
        return;
      }
      if (emails.length === 0) {
        return;
      }
      if (event.key === "j" || event.key === "ArrowDown") {
        event.preventDefault();
        const currentIndex = emails.findIndex((item) => item.id === selectedEmailId);
        const nextIndex =
          currentIndex < 0 ? 0 : Math.min(currentIndex + 1, emails.length - 1);
        const nextEmail = emails[nextIndex];
        if (nextEmail) {
          selectEmail(nextEmail.id);
        }
        return;
      }
      if (event.key === "k" || event.key === "ArrowUp") {
        event.preventDefault();
        const currentIndex = emails.findIndex((item) => item.id === selectedEmailId);
        const prevIndex = currentIndex < 0 ? 0 : Math.max(currentIndex - 1, 0);
        const prevEmail = emails[prevIndex];
        if (prevEmail) {
          selectEmail(prevEmail.id);
        }
        return;
      }
      if (event.key === "e" && selectedEmail) {
        event.preventDefault();
        if (!isMutating) {
          void toggleHandled(selectedEmail.id, !selectedEmail.is_handled);
        }
        return;
      }
      if (event.key === "o" && selectedEmail) {
        event.preventDefault();
        window.open(buildGmailThreadUrl(selectedEmail.thread_id), "_blank", "noopener,noreferrer");
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    emails,
    isDisconnectOpen,
    isMutating,
    searchQuery,
    selectEmail,
    selectedEmail,
    selectedEmailId,
    setSearchQuery,
    toggleHandled,
  ]);

  const badge = getStatusBadge(connection);
  const isReaderOpen = (selectedDetail ?? selectedEmail) !== null;
  const combinedError = connectionError ?? listError ?? errorMessage;
  const oauthConfigured = connection?.oauth_configured ?? true;
  const isConnected = connection?.status === "connected";
  const isNeedsReauth = connection?.status === "needs_reauth";
  const pendingCount = stats?.pending ?? 0;
  const isRateLimited = Boolean(stats?.triage.rate_limited);
  const totalSyncedCount = stats ? stats.classified + stats.pending : total;
  const hasAnyEmails = totalSyncedCount > 0 || (stats?.done ?? 0) > 0 || total > 0;
  const hasActiveFilters =
    activeTab !== "all" || activeTopic !== null || searchQuery.trim().length > 0;
  const showFilterBar = (isConnected || isNeedsReauth) && (hasAnyEmails || hasActiveFilters);
  const hasPrevPage = offset > 0;
  const hasNextPage = offset + emails.length < total;

  return (
    <div
      ref={stageRef}
      className="flex-1 min-w-0 min-h-0 flex flex-col lg:flex-row lg:h-full lg:overflow-hidden"
    >
      <main
        id="main-content"
        className="flex-1 min-w-0 lg:min-w-[320px] min-h-0 flex flex-col lg:h-full lg:overflow-hidden"
      >
        <header
          className="shrink-0 flex flex-wrap items-center justify-between gap-4 px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div>
            <div className="flex items-center gap-3">
              <h1 className="font-editorial text-[26px] font-medium tracking-tight m-0">Emails</h1>
              <span
                className="font-mono-tech text-[12px] px-2.5 py-0.5 rounded-md border"
                style={{
                  backgroundColor: badge.bg,
                  borderColor: badge.border,
                  color: badge.color,
                }}
              >
                {badge.label}
              </span>
              {isConnected && (
                <span
                  data-testid="gmail-scope-badge"
                  className="font-mono-tech text-[11px] px-2 py-0.5 rounded border"
                  style={{
                    backgroundColor: connection?.can_write
                      ? "var(--accent-soft)"
                      : "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: connection?.can_write ? "var(--accent)" : "var(--ink-muted)",
                  }}
                >
                  {connection?.can_write ? "Write enabled" : "Read-only"}
                </span>
              )}
            </div>
            <p className="font-mono-tech text-[13px] mt-1" style={{ color: "var(--ink-muted)" }}>
              {connection?.gmail_address
                ? `${connection.gmail_address} · ${formatSyncSummary(latestRun, isSyncing, total)}`
                : "Read-only Gmail OAuth 2.0 connection"}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {isConnected && !hasAnyEmails && (
              <button
                type="button"
                onClick={() => void triggerSync("initial")}
                disabled={isSyncing || isSubmitting}
                className="ob-btn ob-btn-primary"
              >
                <Download size={15} aria-hidden="true" />
                <span>{isSyncing ? "Fetching..." : "Fetch emails"}</span>
              </button>
            )}

            {isConnected && hasAnyEmails && (
              <>
                <button
                  type="button"
                  onClick={() => void triggerSync("older")}
                  disabled={isSyncing || isSubmitting}
                  className="ob-btn ob-btn-secondary"
                >
                  <History size={15} aria-hidden="true" />
                  <span>Fetch more</span>
                </button>
                <button
                  type="button"
                  onClick={() => void triggerSync("new")}
                  disabled={isSyncing || isSubmitting}
                  className="ob-btn ob-btn-primary"
                >
                  <RefreshCw
                    size={15}
                    aria-hidden="true"
                    className={isSyncing ? "animate-spin" : undefined}
                  />
                  <span>{isSyncing ? "Syncing..." : "Sync new"}</span>
                </button>
              </>
            )}

            {(isConnected || isNeedsReauth) && pendingCount > 0 && !isTriaging && (
              <button
                type="button"
                onClick={() => void startTriage()}
                disabled={isStartingTriage || isSyncing}
                className="ob-btn ob-btn-primary"
              >
                <Sparkles size={15} aria-hidden="true" />
                <span>{isStartingTriage ? "Starting..." : `Start sorting (${pendingCount})`}</span>
              </button>
            )}

            {(isConnected || isNeedsReauth) && (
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

        <div data-testid="email-scroll-pane" className="flex-1 min-h-0 flex flex-col overflow-y-auto">
          {showFilterBar && (
            <EmailFilterBar
              activeTab={activeTab}
              activeTopic={activeTopic}
              searchQuery={searchQuery}
              stats={stats}
              activeCountInView={total}
              isMutating={isMutating}
              onSelectTab={setActiveTab}
              onSelectTopic={setActiveTopic}
              onChangeQuery={setSearchQuery}
              onMarkAllDone={(tray) => void markAllTrayDone(tray)}
            />
          )}

        {undoToast && (
          <div className="px-6 pt-4">
            <div
              role="status"
              data-testid="email-undo-toast"
              className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent)",
                color: "var(--ink-primary)",
              }}
            >
              <span>{undoToast.message}</span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={isMutating}
                  onClick={() => void undoLastHandled()}
                  className="ob-btn ob-btn-secondary min-h-[32px] px-3 text-[13px]"
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  <span>Undo</span>
                </button>
                <button
                  type="button"
                  aria-label="Dismiss notice"
                  onClick={dismissUndoToast}
                  className="p-1 rounded hover:opacity-80 cursor-pointer"
                  style={{ color: "var(--ink-muted)" }}
                >
                  <X size={14} aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
        )}

        {isNeedsReauth && (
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
                    {connection?.last_error ??
                      "Gmail authorization expired or was revoked. Reconnect Gmail to resume sync."}
                  </p>
                  <p className="m-0 mt-1" style={{ color: "var(--ink-secondary)" }}>
                    Local email history preserved. All synced local emails, triage
                    classifications, and corrections remain intact.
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

        {isConnected && connection?.can_write === false && (
          <div className="px-6 pt-4">
            <div
              role="status"
              data-testid="gmail-readonly-upgrade-banner"
              className="flex flex-wrap items-center justify-between gap-3 p-3.5 rounded-md border text-[13px] leading-snug"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-strong)",
                color: "var(--ink-primary)",
              }}
            >
              <div>
                <p className="font-medium m-0">
                  Gmail đang ở chế độ chỉ đọc (<code>gmail.readonly</code>)
                </p>
                <p className="m-0 mt-0.5 text-[12px]" style={{ color: "var(--ink-secondary)" }}>
                  {connection.write_scope_notice ??
                    "Cần nâng cấp OAuth (gmail.compose, gmail.modify) để Assistant tạo Draft, gắn nhãn, gửi hoặc chuyển thư vào Thùng rác."}
                </p>
              </div>
              <button
                type="button"
                data-testid="upgrade-gmail-write-btn"
                onClick={() => void upgradeGmailWrite()}
                disabled={isSubmitting || !oauthConfigured}
                className="ob-btn ob-btn-primary min-h-[34px] px-3 text-[12px]"
              >
                <Sparkles size={14} aria-hidden="true" />
                <span>{isSubmitting ? "Redirecting..." : "Upgrade Gmail Permissions"}</span>
              </button>
            </div>
          </div>
        )}

        {syncNotice && (
          <div className="px-6 pt-4">
            <div
              role="status"
              className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-primary)",
              }}
            >
              <span>{syncNotice}</span>
            </div>
          </div>
        )}

        {(isSyncing || (isTriaging && !isRateLimited)) && (
          <div className="px-6 pt-4 space-y-2">
            {isSyncing && (
              <div
                className="p-3 rounded-md border space-y-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <div className="flex items-center justify-between text-[13px] font-mono-tech">
                  <span>{formatSyncSummary(latestRun, true, total)}</span>
                  {latestRun && latestRun.total_count > 0 && (
                    <span style={{ color: "var(--ink-muted)" }}>
                      {Math.min(
                        100,
                        Math.round((latestRun.fetched_count / latestRun.total_count) * 100),
                      )}
                      %
                    </span>
                  )}
                </div>
                <div
                  role="progressbar"
                  aria-label="Gmail sync progress"
                  aria-valuemin={0}
                  aria-valuemax={Math.max(1, latestRun?.total_count ?? 1)}
                  aria-valuenow={latestRun?.fetched_count ?? 0}
                  className="w-full h-1.5 rounded-full overflow-hidden"
                  style={{ backgroundColor: "var(--bg-elevated)" }}
                >
                  <div
                    className="h-full transition-all"
                    style={{
                      backgroundColor: "var(--accent)",
                      width: `${
                        latestRun && latestRun.total_count > 0
                          ? Math.min(
                              100,
                              Math.round((latestRun.fetched_count / latestRun.total_count) * 100),
                            )
                          : 35
                      }%`,
                    }}
                  />
                </div>
              </div>
            )}

            {isTriaging && !isRateLimited && stats && (
              <div
                className="p-3 rounded-md border space-y-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <div className="flex items-center justify-between text-[13px] font-mono-tech">
                  <span>
                    Triaging emails · {stats.triage.run_classified}/{stats.triage.run_total}{" "}
                    classified
                  </span>
                  <span style={{ color: "var(--ink-muted)" }}>
                    {stats.triage.run_total > 0
                      ? Math.min(
                          100,
                          Math.round(
                            (stats.triage.run_classified / stats.triage.run_total) * 100,
                          ),
                        )
                      : 0}
                    %
                  </span>
                </div>
                <div
                  role="progressbar"
                  aria-label="Email triage progress"
                  aria-valuemin={0}
                  aria-valuemax={Math.max(1, stats.triage.run_total)}
                  aria-valuenow={stats.triage.run_classified}
                  className="w-full h-1.5 rounded-full overflow-hidden"
                  style={{ backgroundColor: "var(--bg-elevated)" }}
                >
                  <div
                    className="h-full transition-all"
                    style={{
                      backgroundColor: "var(--accent)",
                      width: `${
                        stats.triage.run_total > 0
                          ? Math.min(
                              100,
                              Math.round(
                                (stats.triage.run_classified / stats.triage.run_total) * 100,
                              ),
                            )
                          : 0
                      }%`,
                    }}
                  />
                </div>
              </div>
            )}
          </div>
        )}

        {isRateLimited && stats && (
          <div className="px-6 pt-4">
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-3 p-3.5 rounded-md border text-[13px] leading-snug"
              style={{
                backgroundColor: "var(--danger-soft)",
                borderColor: "var(--danger)",
                color: "var(--ink-primary)",
              }}
            >
              <div className="flex items-center gap-2.5">
                <Clock size={16} aria-hidden="true" style={{ color: "var(--danger)" }} />
                <span>
                  Triage paused for classifier rate limit (HTTP 429). Next retry at{" "}
                  <span className="font-mono-tech font-medium">
                    {formatUtcTimestamp(stats.triage.next_retry_at, {
                      includeSeconds: true,
                      fallback: "shortly",
                    })}
                  </span>{" "}
                  ({stats.triage.run_classified}/{stats.triage.run_total} classified).
                </span>
              </div>
              <button
                type="button"
                onClick={() => void startTriage()}
                disabled={isStartingTriage}
                className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
              >
                <span>{isStartingTriage ? "Resuming..." : "Resume now"}</span>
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
                onClick={() => {
                  void reload();
                  void reloadEmails();
                }}
                disabled={isLoading || isSubmitting || isLoadingList}
                className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
              >
                Retry
              </button>
            </div>
          </div>
        )}

        <section
          aria-label="Gmail connection and triage workspace"
          className={
            emails.length > 0
              ? "flex-1 p-6 space-y-4"
              : "flex-1 flex items-center justify-center p-6"
          }
        >
          {isLoading || (isLoadingList && emails.length === 0 && (isConnected || isNeedsReauth)) ? (
            <p
              className="font-mono-tech text-[13px]"
              role="status"
              style={{ color: "var(--ink-muted)" }}
            >
              Loading Gmail workspace...
            </p>
          ) : (isConnected || isNeedsReauth) && emails.length > 0 ? (
            <>
              <EmailList
                emails={emails}
                selectedEmailId={selectedEmailId}
                onSelectEmail={(id) => selectEmail(id)}
                onDeselectEmail={() => selectEmail(null)}
              />
              {(hasPrevPage || hasNextPage) && (
                <div
                  className="flex items-center justify-between pt-3 border-t"
                  style={{ borderColor: "var(--border-hairline)" }}
                >
                  <span className="font-mono-tech text-[13px]" style={{ color: "var(--ink-muted)" }}>
                    Showing {offset + 1}–{offset + emails.length} of {total}
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={!hasPrevPage}
                      onClick={() => setOffset(Math.max(0, offset - limit))}
                      className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                    >
                      Previous
                    </button>
                    <button
                      type="button"
                      disabled={!hasNextPage}
                      onClick={() => setOffset(offset + limit)}
                      className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </>
          ) : (isConnected || isNeedsReauth) && emails.length === 0 && (hasAnyEmails || hasActiveFilters) ? (
            <div
              className="max-w-md w-full p-6 rounded-xl border space-y-3"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <h2 className="font-editorial text-[20px] font-medium m-0">
                {searchQuery.trim().length > 0 || activeTopic !== null
                  ? "No matching emails"
                  : activeTab === "done"
                    ? "No done emails yet"
                    : activeTab !== "all"
                      ? `No emails in ${EMAIL_TRAY_LABELS[activeTab]}`
                      : "No matching emails"}
              </h2>
              <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
                {searchQuery.trim().length > 0 || activeTopic !== null
                  ? "No emails match your active tray, topic, or search filters."
                  : activeTab === "done"
                    ? "Emails marked Done appear here for reference or Undo."
                    : "All caught up in this view, or no emails match your active filters."}
              </p>
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={resetFilters}
                  className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                >
                  Reset filters
                </button>
              )}
            </div>
          ) : isConnected ? (
            <div
              className="max-w-lg w-full p-6 rounded-xl border space-y-4"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center gap-2.5">
                <CheckCircle2 size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
                <h2 className="font-editorial text-[21px] font-medium m-0">Read-only Gmail access active</h2>
              </div>
              <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
                Connected to{" "}
                <span className="font-mono-tech font-medium">
                  {connection.gmail_address ?? "your Gmail account"}
                </span>{" "}
                with strictly read-only <span className="font-mono-tech">gmail.readonly</span> access.
                Click <strong>Fetch emails</strong> above to sync your inbox without altering any
                messages in Gmail.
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
          ) : isNeedsReauth ? (
            <div
              className="max-w-lg w-full p-6 rounded-xl border space-y-3"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center gap-2.5">
                <Mail size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
                <h2 className="font-editorial text-[21px] font-medium m-0">Gmail sync paused</h2>
              </div>
              <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
                Background Gmail sync is paused until you re-authorize read-only access for{" "}
                <span className="font-mono-tech font-medium">
                  {connection?.gmail_address ?? "your Gmail account"}
                </span>
                . Use <strong>Reconnect Gmail</strong> above to resume without losing any synced
                emails or triage history.
              </p>
            </div>
          ) : (
            <div
              className="max-w-lg w-full p-6 rounded-xl border space-y-4"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center gap-2.5">
                <Mail size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
                <h2 className="font-editorial text-[21px] font-medium m-0">Connect your Gmail inbox</h2>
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
        </div>

        {(isConnected || isNeedsReauth) &&
          stats !== null &&
          (stats.classified > 0 || stats.pending > 0 || total > 0) && (
            <footer
              data-testid="email-triage-footer"
              className="shrink-0 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-6 py-2 border-t font-mono-tech text-[11px]"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-surface)",
                color: "var(--ink-muted)",
              }}
            >
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span>Classified: {stats.classified}</span>
                {stats.pending > 0 && <span>Pending: {stats.pending}</span>}
                <span>
                  Agreement:{" "}
                  {stats.agreement !== null ? `${Math.round(stats.agreement * 100)}%` : "—"}
                </span>
                <span>Est. cost: ${stats.estimated_usd.toFixed(4)}</span>
                <span aria-hidden="true">·</span>
                <span>needs_reply: {stats.needs_reply}</span>
                <span>updates: {stats.updates}</span>
                <span>promotional: {stats.promotional}</span>
                <span>sales: {stats.sales}</span>
                <span>spam: {stats.spam}</span>
              </div>
              <div
                data-testid="email-keyboard-hints"
                className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px]"
                style={{ color: "var(--ink-muted)" }}
              >
                <span>j/k or ↑/↓ navigate</span>
                <span aria-hidden="true">·</span>
                <span>e Done/Undo</span>
                <span aria-hidden="true">·</span>
                <span>o open in Gmail</span>
                <span aria-hidden="true">·</span>
                <span>esc close</span>
              </div>
            </footer>
          )}
      </main>

      {isReaderOpen && (
        <>
          <ResizeHandle
            label="Resize email split pane"
            value={readerResize.width}
            min={readerResize.clampedMin}
            max={readerResize.clampedMax}
            isDragging={readerResize.isDragging}
            onPointerDown={readerResize.handlePointerDown}
            onKeyDown={readerResize.handleKeyDown}
            onReset={readerResize.resetWidth}
            testId="email-reader-resize-handle"
          />

          <EmailReaderPane
            email={selectedEmail}
            detail={selectedDetail}
            isLoadingDetail={isLoadingDetail}
            detailError={detailError}
            isMutating={isMutating}
            width={readerResize.width}
            onRetryDetail={retryDetail}
            onCorrectTray={(emailId, tray) => void correctTray(emailId, tray)}
            onToggleHandled={(emailId, handled) => void toggleHandled(emailId, handled)}
            onClose={() => selectEmail(null)}
          />
        </>
      )}

      <EmailDisconnectModal
        isOpen={isDisconnectOpen}
        gmailAddress={connection?.gmail_address ?? null}
        isSubmitting={isSubmitting}
        onConfirm={handleConfirmDisconnect}
        onClose={handleCloseDisconnect}
      />
    </div>
  );
}
