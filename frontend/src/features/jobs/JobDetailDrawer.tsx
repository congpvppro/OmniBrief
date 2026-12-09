import {
  Bookmark,
  Calendar,
  Check,
  ExternalLink,
  EyeOff,
  Layers,
  MapPin,
  Trash2,
  X,
} from "lucide-react";
import { type CSSProperties, useEffect, useRef } from "react";
import { ResizeHandle } from "../../shared/layout/ResizeHandle";
import { useResizableWidth } from "../../shared/layout/useResizableWidth";
import type { JobPosting, JobPostingStatus } from "./types";
import {
  formatBoardName,
  formatDateLabel,
  formatPostedAge,
  formatSalary,
  ROLE_CATEGORY_LABELS,
  safeExternalUrl,
  SENIORITY_LABELS,
  WORK_MODE_LABELS,
} from "./utils";

interface JobDetailDrawerProps {
  posting: JobPosting | null;
  isLoadingDetail: boolean;
  detailError: string | null;
  isMutating: boolean;
  onRetryDetail: () => void;
  onUpdateStatus: (postingId: string, status: JobPostingStatus) => Promise<void>;
  onDeletePosting: (postingId: string) => Promise<boolean>;
  onSelectSkill?: (skill: string) => void;
  onSelectLabel?: (label: string) => void;
  onClose: () => void;
}

const EMPLOYMENT_LABELS: Record<JobPosting["employment_type"], string> = {
  full_time: "Full-time",
  part_time: "Part-time",
  contract: "Contract",
  internship: "Internship",
  unknown: "",
};

export function JobDetailDrawer({
  posting,
  isLoadingDetail,
  detailError,
  isMutating,
  onRetryDetail,
  onUpdateStatus,
  onDeletePosting,
  onSelectSkill,
  onSelectLabel,
  onClose,
}: JobDetailDrawerProps) {
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const wasOpenRef = useRef(false);
  const drawerResize = useResizableWidth({
    storageKey: "omnibrief_pane_job_drawer_width",
    defaultWidth: 672,
    minWidth: 420,
    maxWidth: () =>
      typeof window === "undefined" ? 1152 : Math.max(420, Math.floor(window.innerWidth * 0.9)),
    direction: "left",
  });

  const isOpen = posting !== null;

  useEffect(() => {
    if (isOpen && !wasOpenRef.current) {
      previousFocusRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      wasOpenRef.current = true;
      closeButtonRef.current?.focus();
    } else if (!isOpen && wasOpenRef.current) {
      wasOpenRef.current = false;
      previousFocusRef.current?.focus();
      previousFocusRef.current = null;
    }
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose]);

  if (!posting) {
    return null;
  }

  const safeApplyUrl = safeExternalUrl(posting.apply_url);
  const salaryLabel = formatSalary(posting);
  const hasSalary = posting.salary_min !== null || posting.salary_max !== null;
  const locationLabel =
    posting.city ?? posting.location_raw ?? posting.country ?? "Location flexible";
  const seniorityLabel = SENIORITY_LABELS[posting.seniority];
  const employmentLabel = EMPLOYMENT_LABELS[posting.employment_type];
  const postedDate = formatDateLabel(posting.posted_at);
  const deadlineDate = formatDateLabel(posting.expires_at);
  const isSaved = posting.status === "saved";
  const isApplied = posting.status === "applied";
  const isIgnored = posting.status === "ignored";

  const paragraphs = posting.description_clean
    ? posting.description_clean
        .split(/\n{2,}/)
        .map((chunk) => chunk.trim())
        .filter((chunk) => chunk.length > 0)
    : [];

  const drawerStyle: CSSProperties & Record<"--drawer-width", string> = {
    backgroundColor: "var(--bg-surface)",
    borderColor: "var(--border-hairline)",
    color: "var(--ink-primary)",
    "--drawer-width": `${drawerResize.width}px`,
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      style={{ backgroundColor: "rgba(18, 18, 16, 0.72)" }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="job-detail-drawer-title"
        className="w-full lg:w-[var(--drawer-width)] max-w-full h-full flex border-l overflow-hidden"
        style={drawerStyle}
      >
        <ResizeHandle
          label="Resize job detail drawer"
          value={drawerResize.width}
          min={drawerResize.clampedMin}
          max={drawerResize.clampedMax}
          isDragging={drawerResize.isDragging}
          onPointerDown={drawerResize.handlePointerDown}
          onKeyDown={drawerResize.handleKeyDown}
          onReset={drawerResize.resetWidth}
          testId="job-drawer-resize-handle"
        />
        <div className="flex-1 min-w-0 h-full flex flex-col overflow-hidden">
        {/* Drawer Header */}
        <div
          className="flex items-start justify-between gap-4 px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="min-w-0 space-y-1">
            <div
              className="flex flex-wrap items-center gap-2 font-mono-tech text-[12px]"
              style={{ color: "var(--ink-muted)" }}
            >
              <span className="font-medium" style={{ color: "var(--ink-secondary)" }}>
                {posting.company}
              </span>
              <span aria-hidden="true">·</span>
              <span>{formatBoardName(posting.primary_board)}</span>
              <span aria-hidden="true">·</span>
              <span>{formatPostedAge(posting.posted_at)}</span>
              {posting.is_expired && (
                <span
                  className="px-1.5 py-0.5 rounded border"
                  style={{
                    backgroundColor: "var(--danger-soft)",
                    borderColor: "var(--danger)",
                    color: "var(--danger)",
                  }}
                >
                  Expired
                </span>
              )}
            </div>
            <h2
              id="job-detail-drawer-title"
              className="font-editorial text-[24px] font-medium leading-snug m-0"
            >
              {posting.title}
            </h2>
          </div>

          <button
            ref={closeButtonRef}
            type="button"
            onClick={onClose}
            aria-label="Close job detail"
            className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px] shrink-0"
          >
            <X size={15} aria-hidden="true" />
            <span>Close</span>
          </button>
        </div>

        {/* Action Strip */}
        <div
          className="flex flex-wrap items-center justify-between gap-3 px-6 py-3 border-b"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={isMutating}
              onClick={() => void onUpdateStatus(posting.id, isSaved ? "new" : "saved")}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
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
              <Bookmark size={14} aria-hidden="true" />
              <span>{isSaved ? "Saved" : "Save"}</span>
            </button>

            <button
              type="button"
              disabled={isMutating}
              onClick={() => void onUpdateStatus(posting.id, isApplied ? "new" : "applied")}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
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
              <Check size={14} aria-hidden="true" />
              <span>{isApplied ? "Applied" : "Mark applied"}</span>
            </button>

            <button
              type="button"
              disabled={isMutating}
              onClick={() => void onUpdateStatus(posting.id, isIgnored ? "new" : "ignored")}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
              style={
                isIgnored
                  ? {
                      backgroundColor: "var(--danger-soft)",
                      borderColor: "var(--danger)",
                      color: "var(--danger)",
                    }
                  : undefined
              }
            >
              <EyeOff size={14} aria-hidden="true" />
              <span>{isIgnored ? "Ignored" : "Ignore"}</span>
            </button>

            <button
              type="button"
              disabled={isMutating}
              onClick={() => void onDeletePosting(posting.id)}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
              style={{ color: "var(--danger)" }}
            >
              <Trash2 size={14} aria-hidden="true" />
              <span>Delete</span>
            </button>
          </div>

          {safeApplyUrl ? (
            <a
              href={safeApplyUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="ob-btn ob-btn-primary min-h-[36px] px-4 text-[13px] no-underline"
            >
              <span>Apply Now</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
          ) : (
            <span className="font-mono-tech text-[12px]" style={{ color: "var(--ink-muted)" }}>
              Apply URL unavailable
            </span>
          )}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-6 py-5 space-y-6">
          {detailError && (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
              style={{
                backgroundColor: "var(--danger-soft)",
                borderColor: "var(--danger)",
                color: "var(--danger)",
              }}
            >
              <span>{detailError}</span>
              <button
                type="button"
                onClick={onRetryDetail}
                className="ob-btn ob-btn-secondary min-h-[32px] px-3 text-[12px]"
              >
                Retry
              </button>
            </div>
          )}

          {/* Key Metadata & Deadlines */}
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="font-mono-tech text-[12px] font-medium px-2.5 py-1 rounded border"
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
              className="font-mono-tech text-[12px] px-2.5 py-1 rounded border"
              style={{
                backgroundColor: "var(--bg-elevated)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-primary)",
              }}
            >
              {ROLE_CATEGORY_LABELS[posting.role_category]}
            </span>

            <span
              className="font-mono-tech text-[12px] px-2.5 py-1 rounded border"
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
                className="font-mono-tech text-[12px] px-2.5 py-1 rounded border"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-muted)",
                }}
              >
                {seniorityLabel}
              </span>
            )}

            {employmentLabel && (
              <span
                className="font-mono-tech text-[12px] px-2.5 py-1 rounded border"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-muted)",
                }}
              >
                {employmentLabel}
              </span>
            )}
          </div>

          <div
            className="flex flex-wrap items-center gap-4 text-[13px]"
            style={{ color: "var(--ink-secondary)" }}
          >
            <span className="inline-flex items-center gap-1.5">
              <MapPin size={14} aria-hidden="true" style={{ color: "var(--ink-muted)" }} />
              <span>{locationLabel}</span>
            </span>

            {postedDate && (
              <span className="inline-flex items-center gap-1.5 font-mono-tech text-[12px]">
                <Calendar size={13} aria-hidden="true" style={{ color: "var(--ink-muted)" }} />
                <span>Posted {postedDate}</span>
              </span>
            )}

            {deadlineDate && (
              <span
                className="inline-flex items-center gap-1.5 font-mono-tech text-[12px]"
                style={{ color: posting.is_expired ? "var(--danger)" : "var(--ink-secondary)" }}
              >
                <Calendar size={13} aria-hidden="true" />
                <span>Deadline {deadlineDate}</span>
              </span>
            )}
          </div>

          {/* Sanitized Plain-Text Job Description */}
          <section aria-label="Job description" className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-[14px] font-semibold m-0" style={{ color: "var(--ink-primary)" }}>
                Role Description
              </h3>
              {isLoadingDetail && (
                <span className="font-mono-tech text-[12px]" style={{ color: "var(--ink-muted)" }}>
                  Refreshing...
                </span>
              )}
            </div>

            {paragraphs.length > 0 ? (
              <div
                className="p-4 rounded-lg border space-y-3 max-w-[65ch]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                {paragraphs.map((para, idx) => (
                  <p
                    key={idx}
                    className="text-[14px] leading-relaxed whitespace-pre-line m-0"
                    style={{ color: "var(--ink-secondary)" }}
                  >
                    {para}
                  </p>
                ))}
              </div>
            ) : (
              <p className="text-[13px] m-0" style={{ color: "var(--ink-muted)" }}>
                No description text was provided by the source board.
              </p>
            )}
          </section>

          {/* Skills, Labels, and Source Tags */}
          {(posting.skills.length > 0 ||
            posting.source_tags.length > 0 ||
            posting.labels.length > 0) && (
            <section aria-label="Skills and tags" className="space-y-3">
              {posting.skills.length > 0 && (
                <div className="space-y-1.5">
                  <h4
                    className="text-[12px] font-medium uppercase tracking-wider m-0"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Extracted Skills
                  </h4>
                  <div className="flex flex-wrap gap-1.5">
                    {posting.skills.map((skill) =>
                      onSelectSkill ? (
                        <button
                          key={skill}
                          type="button"
                          onClick={() => onSelectSkill(skill)}
                          className="font-mono-tech text-[12px] px-2 py-0.5 rounded border cursor-pointer"
                          style={{
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--accent)",
                            color: "var(--accent)",
                          }}
                        >
                          {skill}
                        </button>
                      ) : (
                        <span
                          key={skill}
                          className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                          style={{
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--accent)",
                            color: "var(--accent)",
                          }}
                        >
                          {skill}
                        </span>
                      ),
                    )}
                  </div>
                </div>
              )}

              {posting.source_tags.length > 0 && (
                <div className="space-y-1.5">
                  <h4
                    className="text-[12px] font-medium uppercase tracking-wider m-0"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Native Board Tags
                  </h4>
                  <div className="flex flex-wrap gap-1.5">
                    {posting.source_tags.map((tag) => (
                      <span
                        key={tag}
                        className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-secondary)",
                        }}
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {posting.labels.length > 0 && (
                <div className="space-y-1.5">
                  <h4
                    className="text-[12px] font-medium uppercase tracking-wider m-0"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Normalized Labels
                  </h4>
                  <div className="flex flex-wrap gap-1.5">
                    {posting.labels.map((label) =>
                      onSelectLabel ? (
                        <button
                          key={label}
                          type="button"
                          onClick={() => onSelectLabel(label)}
                          className="font-mono-tech text-[12px] px-2 py-0.5 rounded border cursor-pointer"
                          style={{
                            backgroundColor: "var(--bg-canvas)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-muted)",
                          }}
                        >
                          {label}
                        </button>
                      ) : (
                        <span
                          key={label}
                          className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                          style={{
                            backgroundColor: "var(--bg-canvas)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-muted)",
                          }}
                        >
                          {label}
                        </span>
                      ),
                    )}
                  </div>
                </div>
              )}
            </section>
          )}

          {/* Contributing Sources */}
          {posting.seen_sources.length > 0 && (
            <section aria-label="Contributing job boards" className="space-y-2">
              <h3
                className="inline-flex items-center gap-1.5 text-[13px] font-semibold m-0"
                style={{ color: "var(--ink-primary)" }}
              >
                <Layers size={14} aria-hidden="true" style={{ color: "var(--accent)" }} />
                <span>Seen across {posting.seen_sources.length} source(s)</span>
              </h3>
              <ul className="space-y-2 list-none p-0 m-0">
                {posting.seen_sources.map((entry, idx) => {
                  const safeUrl = safeExternalUrl(entry.apply_url);
                  const seenDate = formatDateLabel(entry.seen_at);
                  return (
                    <li
                      key={`${entry.board}-${entry.apply_url}-${idx}`}
                      className="flex flex-wrap items-center justify-between gap-2 p-3 rounded-md border text-[13px]"
                      style={{
                        backgroundColor: "var(--bg-canvas)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <div className="min-w-0">
                        <span className="font-medium">{formatBoardName(entry.board)}</span>
                        {seenDate && (
                          <span
                            className="ml-2 font-mono-tech text-[12px]"
                            style={{ color: "var(--ink-muted)" }}
                          >
                            seen {seenDate}
                          </span>
                        )}
                      </div>
                      {safeUrl && (
                        <a
                          href={safeUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 font-mono-tech text-[12px] no-underline hover:underline"
                          style={{ color: "var(--accent)" }}
                        >
                          <span>Open listing</span>
                          <ExternalLink size={12} aria-hidden="true" />
                        </a>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
        </div>
        </div>
      </div>
    </div>
  );
}
