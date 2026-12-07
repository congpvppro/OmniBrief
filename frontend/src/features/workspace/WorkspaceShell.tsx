import {
  Briefcase,
  LogOut,
  Mail,
  MessageSquare,
  Newspaper,
  RefreshCw,
  Rss,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { OwnerSession } from "../../shared/api/types";
import { ThemeToggleButton } from "../../shared/theme/ThemeToggleButton";
import type { ThemeMode } from "../../shared/theme/useTheme";
import { EmailWorkspace } from "../email/EmailWorkspace";
import { ArticleList } from "../news/ArticleList";
import { ArticleReaderPane } from "../news/ArticleReaderPane";
import { BriefFilterBar } from "../news/BriefFilterBar";
import { SourcesModal } from "../news/SourcesModal";
import type { SyncRun } from "../news/types";
import { useDailyBrief } from "../news/useDailyBrief";

interface WorkspaceShellProps {
  actor: OwnerSession;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onSignOut: () => Promise<void>;
  isSigningOut: boolean;
  errorMessage?: string | null;
}

type ActiveModuleTab = "news" | "emails" | "jobs";

const PRIMARY_MODULES: ReadonlyArray<{
  id: ActiveModuleTab;
  label: string;
  Icon: typeof Newspaper;
}> = [
  { id: "news", label: "Daily Brief", Icon: Newspaper },
  { id: "emails", label: "Emails", Icon: Mail },
  { id: "jobs", label: "Jobs", Icon: Briefcase },
];

const RESERVED_PHASES = [
  { label: "Assistant", phase: "Phase 4", Icon: MessageSquare },
] as const;

function readInitialTab(): ActiveModuleTab {
  if (typeof window === "undefined") {
    return "news";
  }
  const params = new URLSearchParams(window.location.search);
  const tab = params.get("tab");
  if (tab === "emails" || tab === "jobs") {
    return tab;
  }
  return "news";
}

function formatRelativeTimestamp(isoTimestamp: string | null, nowMs: number): string | null {
  if (!isoTimestamp) {
    return null;
  }
  const parsedMs = Date.parse(isoTimestamp);
  if (Number.isNaN(parsedMs)) {
    return null;
  }
  const diffSeconds = Math.max(0, Math.floor((nowMs - parsedMs) / 1000));
  if (diffSeconds < 60) {
    return "just now";
  }
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) {
    return `${diffMinutes}m ago`;
  }
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) {
    return `${diffHours}h ago`;
  }
  const diffDays = Math.floor(diffHours / 24);
  return `${diffDays}d ago`;
}

function formatSyncStatus(latestRun: SyncRun | null, isSyncing: boolean, nowMs: number): string {
  if (isSyncing) {
    const prefix =
      latestRun?.trigger_type === "scheduled"
        ? "Syncing enabled sources (scheduled)"
        : "Syncing enabled sources";
    const queuedCount = latestRun?.queued_count ?? 0;
    const processedCount = latestRun?.processed_count ?? 0;
    if (latestRun && queuedCount > 0) {
      if (latestRun.progress_stage === "cooldown") {
        return `${prefix} · ${processedCount}/${queuedCount} processed (${latestRun.curated_count} saved) · waiting for rate limit...`;
      }
      return `${prefix} · ${processedCount}/${queuedCount} processed (${latestRun.curated_count} saved)...`;
    }
    return `${prefix}...`;
  }
  if (!latestRun) {
    return "Not synced yet";
  }
  const relativeTime = formatRelativeTimestamp(latestRun.finished_at ?? latestRun.started_at, nowMs);
  const lastSyncedSuffix = relativeTime ? ` · Last synced ${relativeTime}` : "";
  if (latestRun.status === "failed") {
    return `Last sync failed (${latestRun.error_summary ?? "error"})${lastSyncedSuffix}`;
  }
  return `Synced · ${latestRun.curated_count} curated · ${latestRun.deduplicated_count} deduped${lastSyncedSuffix}`;
}

function DailyBriefWorkspace({ errorMessage = null }: { errorMessage?: string | null }) {
  const {
    brief,
    briefDates,
    datesTimezone,
    facets,
    filters,
    hasActiveFilters,
    articles,
    latestRun,
    selectedArticle,
    selectedArticleId,
    selectArticle,
    setDate,
    setCategory,
    setSourceType,
    setSourceId,
    setTag,
    setQuery,
    setOffset,
    resetFilters,
    isLoading,
    isSyncing,
    syncNotice,
    errorMessage: briefErrorMessage,
    reload,
    syncNow,
  } = useDailyBrief();
  const [isSourcesOpen, setSourcesOpen] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const sourcesButtonRef = useRef<HTMLButtonElement | null>(null);
  const handleCloseSources = useCallback(() => {
    setSourcesOpen(false);
    sourcesButtonRef.current?.focus();
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  const activeDateIso = filters.date ?? (brief?.date || new Date().toISOString().slice(0, 10));
  const articleCount = brief?.total ?? 0;
  const combinedError = briefErrorMessage ?? errorMessage;
  const lastSyncTimestamp = latestRun ? (latestRun.finished_at ?? latestRun.started_at) : null;
  const currentOffset = brief?.offset ?? filters.offset;
  const currentLimit = brief?.limit ?? filters.limit;
  const hasPrevPage = currentOffset > 0;
  const hasNextPage = currentOffset + articles.length < articleCount;

  return (
    <>
      <main id="main-content" className="flex flex-col min-w-0">
        <header
          className="flex flex-wrap items-center justify-between gap-4 px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div>
            <div className="flex items-center gap-3">
              <h1 className="font-editorial text-[26px] font-medium tracking-tight m-0">Daily Brief</h1>
              <span
                className="font-mono-tech text-[12px] px-2.5 py-0.5 rounded-md border"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-muted)",
                }}
              >
                {articleCount} {articleCount === 1 ? "article" : "articles"}
              </span>
            </div>
            <p
              className="font-mono-tech text-[13px] mt-1"
              style={{ color: "var(--ink-muted)" }}
              title={lastSyncTimestamp ? `Last sync timestamp: ${lastSyncTimestamp}` : undefined}
            >
              {activeDateIso} · {formatSyncStatus(latestRun, isSyncing, nowMs)}
            </p>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              ref={sourcesButtonRef}
              type="button"
              onClick={() => setSourcesOpen(true)}
              className="ob-btn ob-btn-secondary"
            >
              <Rss size={15} aria-hidden="true" />
              <span>Sources</span>
            </button>

            <button
              type="button"
              onClick={() => void syncNow()}
              disabled={isSyncing}
              className="ob-btn ob-btn-primary"
            >
              <RefreshCw
                size={15}
                aria-hidden="true"
                className={isSyncing ? "animate-spin" : undefined}
              />
              <span>{isSyncing ? "Syncing..." : "Sync Now"}</span>
            </button>
          </div>
        </header>

        <BriefFilterBar
          briefDates={briefDates}
          timezone={datesTimezone}
          facets={facets}
          filters={filters}
          hasActiveFilters={hasActiveFilters}
          onSelectDate={setDate}
          onSelectCategory={setCategory}
          onSelectSourceType={setSourceType}
          onSelectSourceId={setSourceId}
          onSelectTag={setTag}
          onChangeQuery={setQuery}
          onResetFilters={resetFilters}
        />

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
              {briefErrorMessage && (
                <button
                  type="button"
                  onClick={() => void reload()}
                  disabled={isLoading || isSyncing}
                  className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                >
                  Retry
                </button>
              )}
            </div>
          </div>
        )}

        <section
          aria-label="Daily Brief articles"
          className={
            articles.length > 0
              ? "flex-1 p-6 overflow-y-auto space-y-4"
              : "flex-1 flex items-center justify-center p-6"
          }
        >
          {isLoading ? (
            <p
              className="font-mono-tech text-[13px]"
              role="status"
              style={{ color: "var(--ink-muted)" }}
            >
              Loading Daily Brief...
            </p>
          ) : articles.length === 0 ? (
            hasActiveFilters ? (
              <div
                className="max-w-md w-full p-6 rounded-lg border space-y-3"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <h2 className="text-[17px] font-semibold m-0">No matching articles</h2>
                <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
                  No articles match your active date, source, tag, or search filters.
                </p>
                <button
                  type="button"
                  onClick={resetFilters}
                  className="ob-btn ob-btn-secondary text-[13px]"
                >
                  Reset filters
                </button>
              </div>
            ) : (
              <div
                className="max-w-md w-full p-6 rounded-xl border"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <p
                  className="font-mono-tech text-[12px] font-medium mb-2"
                  style={{ color: "var(--accent)" }}
                >
                  Ready for ingestion
                </p>
                <h2 className="font-editorial text-[21px] font-medium m-0">No curated articles yet</h2>
                <p
                  className="text-[14px] leading-relaxed mt-2 mb-0"
                  style={{ color: "var(--ink-muted)" }}
                >
                  Click Sync Now to fetch pre-seeded AI sources, filter duplicates, and generate
                  ranked Vietnamese summaries.
                </p>
              </div>
            )
          ) : (
            <>
              <ArticleList
                articles={articles}
                selectedArticleId={selectedArticleId}
                onSelectArticle={selectArticle}
              />

              {(hasPrevPage || hasNextPage) && (
                <div
                  className="flex items-center justify-between pt-3 border-t"
                  style={{ borderColor: "var(--border-hairline)" }}
                >
                  <span className="font-mono-tech text-[13px]" style={{ color: "var(--ink-muted)" }}>
                    Showing {currentOffset + 1}–{currentOffset + articles.length} of {articleCount}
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
            </>
          )}
        </section>
      </main>

      <ArticleReaderPane
        article={selectedArticle}
        timezone={datesTimezone}
        onClose={() => selectArticle(null)}
        onSelectTag={(clickedTag) => setTag(filters.tag === clickedTag ? null : clickedTag)}
      />

      <SourcesModal isOpen={isSourcesOpen} onClose={handleCloseSources} />
    </>
  );
}

function JobsPlaceholderWorkspace({ errorMessage = null }: { errorMessage?: string | null }) {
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
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent)",
                color: "var(--accent)",
              }}
            >
              Job Scout · Phase 3
            </span>
          </div>
          <p className="font-mono-tech text-[13px] mt-1 mb-0" style={{ color: "var(--ink-muted)" }}>
            Full-canvas job discovery across JobSpy, direct company ATS boards, and Vietnam portals
          </p>
        </div>
      </header>

      {errorMessage && (
        <div className="px-6 pt-4">
          <div
            role="alert"
            className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger)",
              color: "var(--danger)",
            }}
          >
            <span>{errorMessage}</span>
          </div>
        </div>
      )}

      <section
        aria-label="Jobs workspace"
        className="flex-1 p-6 overflow-y-auto flex items-center justify-center"
      >
        <div
          className="max-w-3xl w-full p-7 rounded-xl border space-y-6"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="space-y-2">
            <p
              className="font-mono-tech text-[12px] uppercase tracking-wider m-0"
              style={{ color: "var(--accent)" }}
            >
              Full-canvas discovery ready
            </p>
            <h2 className="font-editorial text-[24px] font-medium leading-snug m-0">
              Engineering & AI Job Scout workspace
            </h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
              Dedicated full-width canvas for multi-board job aggregation, Source-First Hybrid
              Labeling, cross-source deduplication, and 21-day deadline pruning.
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {[
              {
                title: "JobSpy Global & VN",
                detail: "LinkedIn and Indeed queries across Vietnam and Global Remote roles.",
              },
              {
                title: "Direct Company ATS",
                detail: "Greenhouse, Lever, Ashby, and Workday primary-source career boards.",
              },
              {
                title: "Vietnam Native Portals",
                detail: "TopDev, VietnamWorks, and ITViec with native taxonomy and VND/USD salaries.",
              },
            ].map((track) => (
              <div
                key={track.title}
                className="p-4 rounded-lg border space-y-1.5"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <p className="text-[14px] font-semibold m-0" style={{ color: "var(--ink-primary)" }}>
                  {track.title}
                </p>
                <p className="text-[13px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
                  {track.detail}
                </p>
              </div>
            ))}
          </div>
        </div>
      </section>
    </main>
  );
}

export function WorkspaceShell({
  actor,
  theme,
  onToggleTheme,
  onSignOut,
  isSigningOut,
  errorMessage = null,
}: WorkspaceShellProps) {
  const [activeTab, setActiveTab] = useState<ActiveModuleTab>(readInitialTab);

  const selectTab = useCallback((tab: ActiveModuleTab) => {
    setActiveTab(tab);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      if (tab === "emails" || tab === "jobs") {
        url.searchParams.set("tab", tab);
      } else {
        url.searchParams.delete("tab");
      }
      window.history.replaceState({}, "", url.pathname + url.search + url.hash);
    }
  }, []);

  const gridColumnsClass =
    activeTab === "jobs"
      ? "lg:grid-cols-[232px_minmax(0,1fr)]"
      : "lg:grid-cols-[232px_minmax(0,1fr)_minmax(360px,42%)]";

  return (
    <div
      data-testid="workspace-shell-grid"
      className={`min-h-screen flex flex-col lg:grid ${gridColumnsClass}`}
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--ink-primary)" }}
    >
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>

      {/* Left Navigation Rail */}
      <aside
        aria-label="Workspace navigation"
        className="flex flex-col justify-between border-b lg:border-b-0 lg:border-r p-4"
        style={{
          backgroundColor: "var(--bg-rail)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="space-y-6">
          <div className="flex items-center justify-between px-1.5 pt-1">
            <div className="flex items-center gap-2.5">
              <span
                aria-hidden="true"
                className="inline-block w-2.5 h-2.5 rounded-xs"
                style={{ backgroundColor: "var(--accent)" }}
              />
              <span className="font-editorial text-[18px] font-medium tracking-tight">
                OmniBrief
              </span>
            </div>
            <span
              className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
              style={{
                borderColor: "var(--border-hairline)",
                color: "var(--ink-muted)",
              }}
            >
              Phase 3
            </span>
          </div>

          <nav aria-label="Primary modules" className="space-y-5">
            <div className="space-y-1">
              <p
                className="text-[12px] font-medium uppercase tracking-wider px-2.5 mb-2"
                style={{ color: "var(--ink-muted)" }}
              >
                Intelligence
              </p>
              {PRIMARY_MODULES.map(({ id, label, Icon }) => {
                const isActive = activeTab === id;
                return (
                  <button
                    key={id}
                    type="button"
                    aria-current={isActive ? "page" : undefined}
                    onClick={() => selectTab(id)}
                    className="w-full flex items-center justify-between px-2.5 py-2 rounded-md border text-[14px] font-medium text-left cursor-pointer transition-colors"
                    style={
                      isActive
                        ? {
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-primary)",
                          }
                        : {
                            backgroundColor: "transparent",
                            borderColor: "transparent",
                            color: "var(--ink-secondary)",
                          }
                    }
                  >
                    <span className="flex items-center gap-2.5">
                      <Icon
                        size={16}
                        aria-hidden="true"
                        style={{ color: isActive ? "var(--accent)" : "var(--ink-muted)" }}
                      />
                      <span>{label}</span>
                    </span>
                  </button>
                );
              })}
            </div>

            <div>
              <p
                className="text-[12px] font-medium uppercase tracking-wider px-2.5 mb-2"
                style={{ color: "var(--ink-muted)" }}
              >
                Reserved
              </p>
              <ul className="space-y-1 list-none p-0 m-0">
                {RESERVED_PHASES.map(({ label, phase, Icon }) => (
                  <li key={label}>
                    <button
                      type="button"
                      disabled
                      aria-disabled="true"
                      className="w-full flex items-center justify-between px-2.5 py-2 rounded-md text-[14px] text-left opacity-50 cursor-not-allowed"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      <span className="flex items-center gap-2.5">
                        <Icon size={15} aria-hidden="true" />
                        <span>{label}</span>
                      </span>
                      <span className="font-mono-tech text-[12px]">{phase}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </nav>
        </div>

        <div
          className="pt-4 mt-6 border-t space-y-3"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="px-1.5">
            <p className="text-[13px] font-medium truncate" title={actor.email}>
              {actor.email}
            </p>
            <p className="font-mono-tech text-[12px] mt-0.5" style={{ color: "var(--ink-muted)" }}>
              Session: {actor.auth_mode}
            </p>
          </div>

          <div className="flex items-center gap-2">
            <ThemeToggleButton theme={theme} onToggle={onToggleTheme} className="flex-1 px-2.5" />

            <button
              type="button"
              onClick={() => void onSignOut()}
              disabled={isSigningOut}
              aria-label="Sign out"
              className="ob-btn ob-btn-secondary min-h-[38px] px-3 text-[13px]"
            >
              <LogOut size={15} aria-hidden="true" />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </aside>

      {activeTab === "jobs" ? (
        <JobsPlaceholderWorkspace errorMessage={errorMessage} />
      ) : activeTab === "emails" ? (
        <EmailWorkspace errorMessage={errorMessage} />
      ) : (
        <DailyBriefWorkspace errorMessage={errorMessage} />
      )}
    </div>
  );
}
