import { Search, SlidersHorizontal, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type {
  BoardDefinition,
  JobPostingFacets,
  JobPostingFilters,
  JobPostingSort,
  JobPostingStatus,
  RoleCategory,
  SeniorityLevel,
  WorkMode,
} from "./types";
import {
  formatBoardName,
  ROLE_CATEGORY_LABELS,
  SENIORITY_LABELS,
  WORK_MODE_LABELS,
} from "./utils";

interface JobFilterBarProps {
  filters: JobPostingFilters;
  facets: JobPostingFacets;
  boards: BoardDefinition[];
  hasActiveFilters: boolean;
  onSelectStatus: (status: JobPostingStatus | null) => void;
  onSelectRoleCategory: (role: RoleCategory | null) => void;
  onSelectWorkMode: (mode: WorkMode | null) => void;
  onSelectSeniority: (seniority: SeniorityLevel | null) => void;
  onSelectBoard: (board: string | null) => void;
  onSelectLabel: (label: string | null) => void;
  onSelectSkill: (skill: string | null) => void;
  onToggleSalaryDisclosed: (value: boolean) => void;
  onToggleIncludeExpired: (value: boolean) => void;
  onChangeQuery: (query: string) => void;
  onChangeSort: (sort: JobPostingSort) => void;
  onResetFilters: () => void;
}

const STATUS_TABS: ReadonlyArray<{ id: JobPostingStatus | null; label: string }> = [
  { id: null, label: "All" },
  { id: "new", label: "New" },
  { id: "saved", label: "Saved" },
  { id: "applied", label: "Applied" },
  { id: "ignored", label: "Ignored" },
];

const WORK_MODE_CHIPS: ReadonlyArray<{ id: WorkMode; label: string }> = [
  { id: "remote", label: WORK_MODE_LABELS.remote },
  { id: "hybrid", label: WORK_MODE_LABELS.hybrid },
  { id: "onsite", label: WORK_MODE_LABELS.onsite },
];

const ROLE_ORDER: ReadonlyArray<RoleCategory> = [
  "ai_ml",
  "backend",
  "fullstack",
  "frontend",
  "data",
  "devops_cloud",
  "mobile",
  "security",
  "product_design",
  "other",
];

const SENIORITY_ORDER: ReadonlyArray<SeniorityLevel> = [
  "intern",
  "junior",
  "mid",
  "senior",
  "staff_lead",
];

function buildCountMap(items: ReadonlyArray<{ value: string; count: number }>): Map<string, number> {
  const map = new Map<string, number>();
  for (const item of items) {
    map.set(item.value, item.count);
  }
  return map;
}

export function JobFilterBar({
  filters,
  facets,
  boards,
  hasActiveFilters,
  onSelectStatus,
  onSelectRoleCategory,
  onSelectWorkMode,
  onSelectSeniority,
  onSelectBoard,
  onSelectLabel,
  onSelectSkill,
  onToggleSalaryDisclosed,
  onToggleIncludeExpired,
  onChangeQuery,
  onChangeSort,
  onResetFilters,
}: JobFilterBarProps) {
  const [searchDraft, setSearchDraft] = useState(filters.query);

  useEffect(() => {
    setSearchDraft(filters.query);
  }, [filters.query]);

  useEffect(() => {
    if (searchDraft === filters.query) {
      return;
    }
    const timer = window.setTimeout(() => {
      onChangeQuery(searchDraft);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [filters.query, onChangeQuery, searchDraft]);

  const roleCounts = useMemo(() => buildCountMap(facets.role_categories), [facets.role_categories]);
  const workModeCounts = useMemo(() => buildCountMap(facets.work_modes), [facets.work_modes]);
  const seniorityCounts = useMemo(() => buildCountMap(facets.seniorities), [facets.seniorities]);
  const boardCounts = useMemo(() => buildCountMap(facets.boards), [facets.boards]);

  const boardOptions = useMemo(() => {
    const ids = new Set<string>();
    for (const item of facets.boards) {
      ids.add(item.value);
    }
    for (const board of boards) {
      ids.add(board.id);
    }
    if (filters.board) {
      ids.add(filters.board);
    }
    return Array.from(ids);
  }, [boards, facets.boards, filters.board]);

  const skillOptions = useMemo(() => {
    const seen = new Set<string>(facets.top_skills.map((s) => s.value));
    const list = [...facets.top_skills];
    if (filters.skill && !seen.has(filters.skill)) {
      list.unshift({ value: filters.skill, count: 0 });
    }
    return list;
  }, [facets.top_skills, filters.skill]);

  const labelOptions = useMemo(() => {
    const seen = new Set<string>(facets.top_labels.map((l) => l.value));
    const list = [...facets.top_labels];
    if (filters.label && !seen.has(filters.label)) {
      list.unshift({ value: filters.label, count: 0 });
    }
    return list;
  }, [facets.top_labels, filters.label]);

  return (
    <section
      aria-label="Job filters"
      className="px-6 py-3.5 border-b space-y-3"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      {/* Pipeline Status Tabs & Search */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="Posting status"
          className="flex flex-wrap items-center gap-1.5"
        >
          {STATUS_TABS.map((tab) => {
            const active = filters.status === tab.id;
            return (
              <button
                key={tab.label}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => onSelectStatus(tab.id)}
                className="min-h-[34px] px-3 rounded-md border text-[13px] font-medium cursor-pointer transition-colors"
                style={
                  active
                    ? {
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent)",
                        color: "var(--accent)",
                      }
                    : {
                        backgroundColor: "var(--bg-canvas)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-secondary)",
                      }
                }
              >
                {tab.label}
              </button>
            );
          })}
        </div>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            onChangeQuery(searchDraft);
          }}
          className="relative min-w-[240px] flex-1 max-w-sm"
        >
          <Search
            size={14}
            aria-hidden="true"
            className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
            style={{ color: "var(--ink-muted)" }}
          />
          <input
            type="search"
            value={searchDraft}
            maxLength={200}
            onChange={(event) => setSearchDraft(event.target.value)}
            placeholder="Filter title, company, stack..."
            aria-label="Filter job postings"
            className="w-full min-h-[36px] pl-8 pr-8 rounded-md border text-[13px]"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          />
          {searchDraft && (
            <button
              type="button"
              aria-label="Clear job search"
              onClick={() => {
                setSearchDraft("");
                onChangeQuery("");
              }}
              className="absolute right-2 top-1/2 -translate-y-1/2 p-1 rounded cursor-pointer bg-transparent border-0"
              style={{ color: "var(--ink-muted)" }}
            >
              <X size={13} aria-hidden="true" />
            </button>
          )}
        </form>
      </div>

      {/* Work Mode Chips + Facet Selects + Toggles */}
      <div className="flex flex-wrap items-center gap-2">
        <div
          role="group"
          aria-label="Filter by work mode"
          className="flex flex-wrap items-center gap-1.5"
        >
          {WORK_MODE_CHIPS.map((mode) => {
            const active = filters.workMode === mode.id;
            const count = workModeCounts.get(mode.id);
            return (
              <button
                key={mode.id}
                type="button"
                aria-pressed={active}
                onClick={() => onSelectWorkMode(active ? null : mode.id)}
                className="min-h-[34px] px-2.5 rounded-md border text-[13px] inline-flex items-center gap-1.5 cursor-pointer transition-colors"
                style={
                  active
                    ? {
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent)",
                        color: "var(--accent)",
                      }
                    : {
                        backgroundColor: "var(--bg-canvas)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-secondary)",
                      }
                }
              >
                <span>{mode.label}</span>
                {count !== undefined && (
                  <span
                    className="font-mono-tech text-[11px] px-1 rounded"
                    style={{
                      backgroundColor: active ? "var(--bg-surface)" : "var(--bg-elevated)",
                      color: active ? "var(--accent)" : "var(--ink-muted)",
                    }}
                  >
                    {count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <select
          aria-label="Filter by role category"
          value={filters.roleCategory ?? ""}
          onChange={(event) =>
            onSelectRoleCategory((event.target.value || null) as RoleCategory | null)
          }
          className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <option value="">All roles</option>
          {ROLE_ORDER.map((roleId) => {
            const count = roleCounts.get(roleId);
            return (
              <option key={roleId} value={roleId}>
                {count !== undefined
                  ? `${ROLE_CATEGORY_LABELS[roleId]} (${count})`
                  : ROLE_CATEGORY_LABELS[roleId]}
              </option>
            );
          })}
        </select>

        <select
          aria-label="Filter by job board"
          value={filters.board ?? ""}
          onChange={(event) => onSelectBoard(event.target.value || null)}
          className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <option value="">All boards</option>
          {boardOptions.map((boardId) => {
            const count = boardCounts.get(boardId);
            const label = formatBoardName(boardId);
            return (
              <option key={boardId} value={boardId}>
                {count !== undefined ? `${label} (${count})` : label}
              </option>
            );
          })}
        </select>

        <select
          aria-label="Filter by seniority"
          value={filters.seniority ?? ""}
          onChange={(event) =>
            onSelectSeniority((event.target.value || null) as SeniorityLevel | null)
          }
          className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <option value="">All seniority</option>
          {SENIORITY_ORDER.map((level) => {
            const count = seniorityCounts.get(level);
            const label = SENIORITY_LABELS[level];
            return (
              <option key={level} value={level}>
                {count !== undefined ? `${label} (${count})` : label}
              </option>
            );
          })}
        </select>

        {skillOptions.length > 0 && (
          <select
            aria-label="Filter by skill"
            value={filters.skill ?? ""}
            onChange={(event) => onSelectSkill(event.target.value || null)}
            className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          >
            <option value="">All skills</option>
            {skillOptions.map((item) => (
              <option key={item.value} value={item.value}>
                {item.count > 0 ? `${item.value} (${item.count})` : item.value}
              </option>
            ))}
          </select>
        )}

        {labelOptions.length > 0 && (
          <select
            aria-label="Filter by label"
            value={filters.label ?? ""}
            onChange={(event) => onSelectLabel(event.target.value || null)}
            className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          >
            <option value="">All labels</option>
            {labelOptions.map((item) => (
              <option key={item.value} value={item.value}>
                {item.count > 0 ? `${item.value} (${item.count})` : item.value}
              </option>
            ))}
          </select>
        )}

        <button
          type="button"
          aria-pressed={filters.salaryDisclosed}
          onClick={() => onToggleSalaryDisclosed(!filters.salaryDisclosed)}
          className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer transition-colors"
          style={
            filters.salaryDisclosed
              ? {
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent)",
                  color: "var(--accent)",
                }
              : {
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-secondary)",
                }
          }
        >
          Salary disclosed
        </button>

        <button
          type="button"
          aria-pressed={filters.includeExpired}
          onClick={() => onToggleIncludeExpired(!filters.includeExpired)}
          className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer transition-colors"
          style={
            filters.includeExpired
              ? {
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent)",
                  color: "var(--accent)",
                }
              : {
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-secondary)",
                }
          }
        >
          Show expired
        </button>

        <div className="flex items-center gap-1.5 ml-auto">
          <SlidersHorizontal size={13} aria-hidden="true" style={{ color: "var(--ink-muted)" }} />
          <select
            aria-label="Sort job postings"
            value={filters.sort}
            onChange={(event) => onChangeSort(event.target.value as JobPostingSort)}
            className="min-h-[34px] px-2.5 rounded-md border text-[13px] cursor-pointer"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          >
            <option value="newest">Newest</option>
            <option value="salary_desc">Highest salary</option>
          </select>

          {hasActiveFilters && (
            <button
              type="button"
              onClick={() => {
                setSearchDraft("");
                onResetFilters();
              }}
              className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
            >
              Clear filters
            </button>
          )}
        </div>
      </div>

      {/* Active label / skill pills */}
      {(filters.label || filters.skill) && (
        <div className="flex flex-wrap items-center gap-2">
          {filters.skill && (
            <button
              type="button"
              onClick={() => onSelectSkill(null)}
              aria-label={`Remove skill filter ${filters.skill}`}
              className="inline-flex items-center gap-1.5 font-mono-tech text-[12px] px-2.5 py-1 rounded-md border cursor-pointer"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent)",
                color: "var(--accent)",
              }}
            >
              <span>Skill: {filters.skill}</span>
              <X size={12} aria-hidden="true" />
            </button>
          )}
          {filters.label && (
            <button
              type="button"
              onClick={() => onSelectLabel(null)}
              aria-label={`Remove label filter ${filters.label}`}
              className="inline-flex items-center gap-1.5 font-mono-tech text-[12px] px-2.5 py-1 rounded-md border cursor-pointer"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent)",
                color: "var(--accent)",
              }}
            >
              <span>Label: {filters.label}</span>
              <X size={12} aria-hidden="true" />
            </button>
          )}
        </div>
      )}
    </section>
  );
}
