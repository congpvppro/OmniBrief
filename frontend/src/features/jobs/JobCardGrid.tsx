import { Bookmark, Check, ExternalLink, EyeOff, Layers, MapPin, Trash2 } from "lucide-react";
import type { JobPosting, JobPostingStatus } from "./types";
import {
  formatBoardName,
  formatPostedAge,
  formatSalary,
  ROLE_CATEGORY_LABELS,
  safeExternalUrl,
  SENIORITY_LABELS,
  WORK_MODE_LABELS,
} from "./utils";

interface JobCardGridProps {
  postings: JobPosting[];
  mutatingPostingId: string | null;
  onOpenDetail: (postingId: string) => void;
  onUpdateStatus: (postingId: string, status: JobPostingStatus) => Promise<void>;
  onDeletePosting: (postingId: string) => Promise<boolean>;
}

export function JobCardGrid({
  postings,
  mutatingPostingId,
  onOpenDetail,
  onUpdateStatus,
  onDeletePosting,
}: JobCardGridProps) {
  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(320px,1fr))] gap-4">
      {postings.map((posting) => {
        const isMutating = mutatingPostingId === posting.id;
        const isSaved = posting.status === "saved";
        const isApplied = posting.status === "applied";
        const isIgnored = posting.status === "ignored";
        const salaryLabel = formatSalary(posting);
        const hasSalary = posting.salary_min !== null || posting.salary_max !== null;
        const locationLabel =
          posting.city ?? posting.location_raw ?? posting.country ?? "Location flexible";
        const seniorityLabel = SENIORITY_LABELS[posting.seniority];
        const safeApplyUrl = safeExternalUrl(posting.apply_url);
        const displayTags = Array.from(
          new Set([...posting.skills, ...posting.source_tags]),
        ).slice(0, 4);
        const uniqueSources = posting.seen_sources.filter(
          (src, idx, list) => list.findIndex((item) => item.board === src.board) === idx,
        );
        const otherSources = uniqueSources.filter((src) => src.board !== posting.primary_board);
        const seenBoardsSummary = uniqueSources.map((src) => formatBoardName(src.board)).join(", ");

        return (
          <article
            key={posting.id}
            onClick={() => onOpenDetail(posting.id)}
            className="ob-card-interactive min-w-0 overflow-hidden flex flex-col justify-between p-5 rounded-xl border gap-4 cursor-pointer"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: isSaved || isApplied ? "var(--accent)" : "var(--border-hairline)",
            }}
          >
            <div className="min-w-0 space-y-3">
              {/* Top provenance row */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span
                  className="text-[13px] font-medium truncate min-w-0"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  {posting.company}
                </span>
                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                  {posting.is_expired && (
                    <span
                      className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded border"
                      style={{
                        backgroundColor: "var(--danger-soft)",
                        borderColor: "var(--danger)",
                        color: "var(--danger)",
                      }}
                    >
                      Expired
                    </span>
                  )}
                  {posting.seen_sources.length > 1 && (
                    <span
                      className="inline-flex items-center gap-1 font-mono-tech text-[11px] px-1.5 py-0.5 rounded border"
                      style={{
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent)",
                        color: "var(--accent)",
                      }}
                      title={`Seen across ${posting.seen_sources.length} boards (${seenBoardsSummary})`}
                    >
                      <Layers size={11} aria-hidden="true" />
                      <span>{posting.seen_sources.length} boards</span>
                    </span>
                  )}
                  <span className="font-mono-tech text-[12px]" style={{ color: "var(--ink-muted)" }}>
                    {formatBoardName(posting.primary_board)} · {formatPostedAge(posting.posted_at)}
                  </span>
                </div>
              </div>

              {/* Title */}
              <h2
                className="font-editorial text-[19px] font-medium leading-snug m-0"
                style={{ color: "var(--ink-primary)" }}
              >
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation();
                    onOpenDetail(posting.id);
                  }}
                  className="text-left bg-transparent border-0 p-0 font-inherit text-inherit cursor-pointer hover:underline"
                >
                  {posting.title}
                </button>
              </h2>

              {/* Salary & Location */}
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className="font-mono-tech text-[12px] font-medium px-2 py-0.5 rounded border"
                  style={
                    hasSalary
                      ? {
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }
                      : {
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-muted)",
                        }
                  }
                >
                  {salaryLabel}
                </span>

                <span
                  className="inline-flex items-center gap-1 text-[12px]"
                  style={{ color: "var(--ink-muted)" }}
                >
                  <MapPin size={12} aria-hidden="true" />
                  <span>{locationLabel}</span>
                </span>
              </div>

              {/* Facet badges */}
              <div className="flex flex-wrap items-center gap-1.5">
                <span
                  className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                  style={{
                    backgroundColor: "var(--bg-elevated)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                >
                  {ROLE_CATEGORY_LABELS[posting.role_category]}
                </span>
                <span
                  className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                  style={{
                    backgroundColor: "var(--bg-canvas)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  {WORK_MODE_LABELS[posting.work_mode]}
                </span>
                {seniorityLabel && (
                  <span
                    className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-muted)",
                    }}
                  >
                    {seniorityLabel}
                  </span>
                )}
              </div>

              {/* Sanitized description preview */}
              {posting.description_clean && (
                <p
                  className="text-[13px] leading-relaxed m-0 line-clamp-3"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  {posting.description_clean}
                </p>
              )}

              {/* Skills / source tags */}
              {displayTags.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {displayTags.map((tag) => (
                    <span
                      key={tag}
                      className="font-mono-tech text-[11px] px-2 py-0.5 rounded border"
                      style={{
                        backgroundColor: "var(--bg-canvas)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-muted)",
                      }}
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              )}

              {/* Multi-board attribution links */}
              {otherSources.length > 0 && (
                <div
                  className="flex flex-wrap items-center gap-1.5"
                  aria-label="Also seen on job boards"
                >
                  <span className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    Also on:
                  </span>
                  {otherSources.map((src) => {
                    const safeSourceUrl = safeExternalUrl(src.apply_url);
                    if (!safeSourceUrl) {
                      return null;
                    }
                    return (
                      <a
                        key={`${src.board}-${src.apply_url}`}
                        href={safeSourceUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        onClick={(event) => event.stopPropagation()}
                        className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded border no-underline hover:opacity-80"
                        style={{
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-secondary)",
                        }}
                        title={`View on ${formatBoardName(src.board)}`}
                      >
                        {formatBoardName(src.board)}
                      </a>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Card Footer Actions */}
            <div
              className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                <button
                  type="button"
                  disabled={isMutating}
                  onClick={(event) => {
                    event.stopPropagation();
                    void onUpdateStatus(posting.id, isSaved ? "new" : "saved");
                  }}
                  className="ob-btn ob-btn-secondary min-h-[32px] px-2.5 text-[12px]"
                  style={
                    isSaved
                      ? {
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }
                      : undefined
                  }
                >
                  <Bookmark size={13} aria-hidden="true" />
                  <span>{isSaved ? "Saved" : "Save"}</span>
                </button>

                <button
                  type="button"
                  disabled={isMutating}
                  onClick={(event) => {
                    event.stopPropagation();
                    void onUpdateStatus(posting.id, isApplied ? "new" : "applied");
                  }}
                  className="ob-btn ob-btn-secondary min-h-[32px] px-2.5 text-[12px]"
                  style={
                    isApplied
                      ? {
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }
                      : undefined
                  }
                >
                  <Check size={13} aria-hidden="true" />
                  <span>{isApplied ? "Applied" : "Mark applied"}</span>
                </button>

                <button
                  type="button"
                  disabled={isMutating}
                  aria-label={`Ignore ${posting.title}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    void onUpdateStatus(posting.id, isIgnored ? "new" : "ignored");
                  }}
                  className="ob-btn ob-btn-secondary min-h-[32px] px-2 text-[12px]"
                  title={isIgnored ? "Restore to New" : "Ignore"}
                >
                  <EyeOff size={13} aria-hidden="true" />
                </button>

                <button
                  type="button"
                  disabled={isMutating}
                  aria-label={`Delete ${posting.title}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    void onDeletePosting(posting.id);
                  }}
                  className="ob-btn ob-btn-secondary min-h-[32px] px-2 text-[12px]"
                  style={{ color: "var(--danger)" }}
                  title="Delete posting"
                >
                  <Trash2 size={13} aria-hidden="true" />
                </button>
              </div>

              {safeApplyUrl && (
                <a
                  href={safeApplyUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={(event) => event.stopPropagation()}
                  className="ob-btn ob-btn-primary min-h-[32px] px-3 text-[12px] no-underline shrink-0"
                >
                  <span>Apply</span>
                  <ExternalLink size={12} aria-hidden="true" />
                </a>
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}
