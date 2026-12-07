import { RefreshCw, SlidersHorizontal } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { JobCardGrid } from "./JobCardGrid";
import { JobDetailDrawer } from "./JobDetailDrawer";
import { JobFilterBar } from "./JobFilterBar";
import { JobsOnboarding } from "./JobsOnboarding";
import { JobWatchesModal } from "./JobWatchesModal";
import type { JobSyncRun } from "./types";
import { useJobScout } from "./useJobScout";

interface JobsWorkspaceProps {
  errorMessage?: string | null;
}

function formatScanStatus(latestRun: JobSyncRun | null, isSyncing: boolean): string {
  if (isSyncing) {
    if (latestRun && latestRun.boards_total > 0) {
      return `Scanning ${latestRun.boards_completed}/${latestRun.boards_total} boards · ${latestRun.fetched_count} fetched (${latestRun.inserted_count} new)...`;
    }
    return "Scanning Job Boards...";
  }
  if (!latestRun) {
    return "JobSpy LinkedIn & Indeed ready";
  }
  if (latestRun.status === "failed") {
    return `Last scan failed (${latestRun.error_summary ?? "error"})`;
  }
  return `Scanned ${latestRun.boards_completed}/${latestRun.boards_total} boards · ${latestRun.inserted_count} new · ${latestRun.deduped_count} deduped`;
}

export function JobsWorkspace({ errorMessage = null }: JobsWorkspaceProps) {
  const {
    boardsMeta,
    watches,
    postings,
    facets,
    total,
    latestRun,
    filters,
    hasActiveFilters,
    setStatusFilter,
    setIncludeExpired,
    setRoleCategory,
    setWorkMode,
    setSeniority,
    setBoard,
    setLabel,
    setSkill,
    setSalaryDisclosed,
    setSearchQuery,
    setSort,
    setOffset,
    resetFilters,
    selectedPosting,
    isLoadingDetail,
    detailError,
    openPostingDrawer,
    closePostingDrawer,
    retryPostingDetail,
    isLoading,
    isSyncing,
    isOnboardingSubmitting,
    mutatingPostingId,
    isWatchSubmitting,
    pendingWatchId,
    watchActionError,
    clearWatchError,
    createWatch,
    updateWatch,
    toggleWatchEnabled,
    deleteWatch,
    syncNotice,
    errorMessage: hookErrorMessage,
    reload,
    completeOnboarding,
    scanNow,
    setPostingStatus,
  } = useJobScout();

  const [isWatchesOpen, setWatchesOpen] = useState(false);
  const watchesButtonRef = useRef<HTMLButtonElement | null>(null);

  const handleCloseWatches = useCallback(() => {
    setWatchesOpen(false);
    watchesButtonRef.current?.focus();
  }, []);

  const combinedError = hookErrorMessage ?? errorMessage;
  const needsOnboarding = !isLoading && watches.length === 0;
  const currentOffset = filters.offset;
  const currentLimit = filters.limit;
  const hasPrevPage = currentOffset > 0;
  const hasNextPage = currentOffset + postings.length < total;

  return (
    <>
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
          </div>

          {watches.length > 0 && (
            <div className="flex items-center gap-2.5">
              <button
                ref={watchesButtonRef}
                type="button"
                onClick={() => setWatchesOpen(true)}
                className="ob-btn ob-btn-secondary"
              >
                <SlidersHorizontal size={15} aria-hidden="true" />
                <span>Watches</span>
              </button>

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
          <JobFilterBar
            filters={filters}
            facets={facets}
            boards={boardsMeta?.boards ?? []}
            hasActiveFilters={hasActiveFilters}
            onSelectStatus={setStatusFilter}
            onSelectRoleCategory={setRoleCategory}
            onSelectWorkMode={setWorkMode}
            onSelectSeniority={setSeniority}
            onSelectBoard={setBoard}
            onSelectLabel={setLabel}
            onSelectSkill={setSkill}
            onToggleSalaryDisclosed={setSalaryDisclosed}
            onToggleIncludeExpired={setIncludeExpired}
            onChangeQuery={setSearchQuery}
            onChangeSort={setSort}
            onResetFilters={resetFilters}
          />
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
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={resetFilters}
                  className="ob-btn ob-btn-secondary text-[13px]"
                >
                  Clear filters
                </button>
              )}
            </div>
          </section>
        ) : (
          <section aria-label="Job postings feed" className="flex-1 p-6 overflow-y-auto space-y-5">
            <JobCardGrid
              postings={postings}
              mutatingPostingId={mutatingPostingId}
              onOpenDetail={openPostingDrawer}
              onUpdateStatus={setPostingStatus}
            />

            {(hasPrevPage || hasNextPage) && (
              <div
                className="flex items-center justify-between pt-3 border-t"
                style={{ borderColor: "var(--border-hairline)" }}
              >
                <span className="font-mono-tech text-[13px]" style={{ color: "var(--ink-muted)" }}>
                  Showing {currentOffset + 1}–{currentOffset + postings.length} of {total}
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={!hasPrevPage}
                    onClick={() => setOffset(Math.max(0, currentOffset - currentLimit))}
                    className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                  >
                    Previous
                  </button>
                  <button
                    type="button"
                    disabled={!hasNextPage}
                    onClick={() => setOffset(currentOffset + currentLimit)}
                    className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </section>
        )}
      </main>

      <JobDetailDrawer
        posting={selectedPosting}
        isLoadingDetail={isLoadingDetail}
        detailError={detailError}
        isMutating={selectedPosting !== null && mutatingPostingId === selectedPosting.id}
        onRetryDetail={retryPostingDetail}
        onUpdateStatus={setPostingStatus}
        onSelectSkill={(clickedSkill) => {
          setSkill(filters.skill === clickedSkill ? null : clickedSkill);
          closePostingDrawer();
        }}
        onSelectLabel={(clickedLabel) => {
          setLabel(filters.label === clickedLabel ? null : clickedLabel);
          closePostingDrawer();
        }}
        onClose={closePostingDrawer}
      />

      <JobWatchesModal
        isOpen={isWatchesOpen}
        watches={watches}
        boards={boardsMeta?.boards ?? []}
        atsPresets={boardsMeta?.ats_presets ?? []}
        isSubmitting={isWatchSubmitting}
        pendingWatchId={pendingWatchId}
        errorMessage={watchActionError}
        onClearError={clearWatchError}
        onCreateWatch={createWatch}
        onUpdateWatch={updateWatch}
        onToggleWatch={toggleWatchEnabled}
        onDeleteWatch={deleteWatch}
        onClose={handleCloseWatches}
      />
    </>
  );
}
