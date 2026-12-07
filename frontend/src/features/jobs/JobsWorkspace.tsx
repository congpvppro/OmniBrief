import { RefreshCw, Search } from "lucide-react";
import { JobCardGrid } from "./JobCardGrid";
import { JobsOnboarding } from "./JobsOnboarding";
import type { JobPostingStatus, JobSyncRun } from "./types";
import { useJobScout } from "./useJobScout";
import { formatBoardName } from "./utils";

interface JobsWorkspaceProps {
  errorMessage?: string | null;
}

const STATUS_TABS: ReadonlyArray<{ id: JobPostingStatus | null; label: string }> = [
  { id: null, label: "All" },
  { id: "new", label: "New" },
  { id: "saved", label: "Saved" },
  { id: "applied", label: "Applied" },
  { id: "ignored", label: "Ignored" },
];

interface BoardResultSummary {
  board: string;
  status: string;
  fetched: number;
  inserted: number;
  error: string | null;
}

function parseBoardResultEntries(boardResults: Record<string, unknown>): BoardResultSummary[] {
  return Object.entries(boardResults).map(([board, raw]) => {
    const entry =
      typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
    return {
      board,
      status: typeof entry.status === "string" ? entry.status : "completed",
      fetched: typeof entry.fetched === "number" ? entry.fetched : 0,
      inserted: typeof entry.inserted === "number" ? entry.inserted : 0,
      error: typeof entry.error === "string" && entry.error.trim() ? entry.error.trim() : null,
    };
  });
}

function formatScanStatus(latestRun: JobSyncRun | null, isSyncing: boolean): string {
  if (isSyncing) {
    if (latestRun && latestRun.boards_total > 0) {
      return `Scanning ${latestRun.boards_completed}/${latestRun.boards_total} boards · ${latestRun.fetched_count} fetched (${latestRun.inserted_count} new)...`;
    }
    return "Scanning Job Boards...";
  }
  if (!latestRun) {
    return "LinkedIn, Indeed, ATS & Vietnam boards ready";
  }
  if (latestRun.status === "failed") {
    return `Last scan failed (${latestRun.error_summary ?? "error"})`;
  }
  const suffix = latestRun.status === "partial" ? " · partial" : "";
  return `Scanned ${latestRun.boards_completed}/${latestRun.boards_total} boards · ${latestRun.inserted_count} new · ${latestRun.deduped_count} deduped${suffix}`;
}

export function JobsWorkspace({ errorMessage = null }: JobsWorkspaceProps) {
  const {
    boardsMeta,
    watches,
    postings,
    total,
    latestRun,
    statusFilter,
    setStatusFilter,
    searchQuery,
    setSearchQuery,
    isLoading,
    isSyncing,
    isOnboardingSubmitting,
    mutatingPostingId,
    syncNotice,
    errorMessage: hookErrorMessage,
    reload,
    completeOnboarding,
    scanNow,
    setPostingStatus,
  } = useJobScout();

  const combinedError = hookErrorMessage ?? errorMessage;
  const needsOnboarding = !isLoading && watches.length === 0;
  const boardSummaries = latestRun ? parseBoardResultEntries(latestRun.board_results) : [];

  return (
    <main id="main-content" className="flex flex-col min-w-0">
      <header
        className="flex flex-wrap items-center justify-between gap-4 px-6 py-4 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <div>
          <div className="flex items-center gap-3">
            <h1 className="font-editorial text-[26px] font-medium tracking-tight m-0">Jobs</h1>
            <span
              className="font-mono-tech text-[12px] px-2.5 py-0.5 rounded-md border"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-muted)",
              }}
            >
              {total} {total === 1 ? "posting" : "postings"}
            </span>
          </div>
          <p className="font-mono-tech text-[13px] mt-1 mb-0" style={{ color: "var(--ink-muted)" }}>
            {formatScanStatus(latestRun, isSyncing)}
          </p>
          {boardSummaries.length > 0 && (
            <div
              className="flex flex-wrap items-center gap-1.5 mt-2"
              aria-label="Per-board scan status"
            >
              {boardSummaries.map((item) => {
                const isFailed = item.status === "failed";
                const isPartial = item.status === "partial" || (item.error !== null && !isFailed);
                return (
                  <span
                    key={item.board}
                    className="inline-flex items-center gap-1 font-mono-tech text-[11px] px-2 py-0.5 rounded border"
                    style={
                      isFailed
                        ? {
                            backgroundColor: "var(--danger-soft)",
                            borderColor: "var(--danger)",
                            color: "var(--danger)",
                          }
                        : isPartial
                          ? {
                              backgroundColor: "var(--accent-soft)",
                              borderColor: "var(--accent)",
                              color: "var(--accent)",
                            }
                          : {
                              backgroundColor: "var(--bg-surface)",
                              borderColor: "var(--border-hairline)",
                              color: "var(--ink-secondary)",
                            }
                    }
                    title={
                      item.error ??
                      `${formatBoardName(item.board)}: ${item.fetched} fetched, ${item.inserted} new`
                    }
                  >
                    <span>{formatBoardName(item.board)}</span>
                    <span>·</span>
                    <span>{isFailed ? "error" : `${item.fetched}`}</span>
                  </span>
                );
              })}
            </div>
          )}
        </div>

        {watches.length > 0 && (
          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => void scanNow()}
              disabled={isSyncing}
              className="ob-btn ob-btn-primary"
            >
              <RefreshCw
                size={15}
                aria-hidden="true"
                className={isSyncing ? "animate-spin" : undefined}
              />
              <span>{isSyncing ? "Scanning..." : "Scan now"}</span>
            </button>
          </div>
        )}
      </header>

      {watches.length > 0 && (
        <div
          className="flex flex-wrap items-center justify-between gap-3 px-6 py-3 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="Posting status">
            {STATUS_TABS.map((tab) => {
              const active = statusFilter === tab.id;
              return (
                <button
                  key={tab.label}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setStatusFilter(tab.id)}
                  className="px-3 py-1 rounded-md border text-[13px] font-medium cursor-pointer transition-colors"
                  style={
                    active
                      ? {
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }
                      : {
                          backgroundColor: "transparent",
                          borderColor: "transparent",
                          color: "var(--ink-secondary)",
                        }
                  }
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          <div className="relative min-w-[220px] flex-1 max-w-xs">
            <Search
              size={14}
              aria-hidden="true"
              className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
              style={{ color: "var(--ink-muted)" }}
            />
            <input
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="Filter title, company, stack..."
              aria-label="Filter job postings"
              className="w-full pl-8 pr-3 py-1.5 rounded-md border text-[13px]"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-primary)",
              }}
            />
          </div>
        </div>
      )}

      {syncNotice && (
        <div className="px-6 pt-4">
          <div
            role="status"
            className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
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

      {!isSyncing && latestRun?.status === "partial" && latestRun.error_summary && (
        <div className="px-6 pt-4">
          <div
            role="status"
            className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger)",
              color: "var(--danger)",
            }}
          >
            <span>Some boards reported errors: {latestRun.error_summary}</span>
          </div>
        </div>
      )}

      {combinedError && (
        <div className="px-6 pt-4">
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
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
              disabled={isLoading || isSyncing}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
            >
              Retry
            </button>
          </div>
        </div>
      )}

      {isLoading ? (
        <section
          aria-label="Jobs workspace"
          className="flex-1 flex items-center justify-center p-6"
        >
          <p className="font-mono-tech text-[13px]" role="status" style={{ color: "var(--ink-muted)" }}>
            Loading Job Scout...
          </p>
        </section>
      ) : needsOnboarding ? (
        <JobsOnboarding
          rolePresets={boardsMeta?.role_presets ?? []}
          atsPresets={boardsMeta?.ats_presets ?? []}
          isSubmitting={isOnboardingSubmitting}
          onSubmit={completeOnboarding}
        />
      ) : postings.length === 0 ? (
        <section
          aria-label="Jobs workspace"
          className="flex-1 flex items-center justify-center p-6"
        >
          <div
            className="max-w-md w-full p-6 rounded-xl border space-y-3"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <h2 className="font-editorial text-[21px] font-medium m-0">No matching job postings</h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
              Click <strong>Scan now</strong> to fetch fresh openings from your enabled Job Boards,
              or clear active filters.
            </p>
          </div>
        </section>
      ) : (
        <section aria-label="Job postings feed" className="flex-1 p-6 overflow-y-auto">
          <JobCardGrid
            postings={postings}
            mutatingPostingId={mutatingPostingId}
            onUpdateStatus={setPostingStatus}
          />
        </section>
      )}
    </main>
  );
}
