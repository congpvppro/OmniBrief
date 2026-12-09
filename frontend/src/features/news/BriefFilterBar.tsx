import { Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { BriefDateBucket, BriefFacets, BriefFilters } from "./types";

interface BriefFilterBarProps {
  briefDates: BriefDateBucket[];
  timezone: string;
  facets: BriefFacets;
  filters: BriefFilters;
  hasActiveFilters: boolean;
  onSelectDate: (date: string | null) => void;
  onSelectCategory: (category: string | null) => void;
  onSelectSourceType: (sourceType: string | null) => void;
  onSelectSourceId: (sourceId: string | null) => void;
  onSelectTag: (tag: string | null) => void;
  onChangeQuery: (query: string) => void;
  onResetFilters: () => void;
}

const SOURCE_TYPE_OPTIONS: ReadonlyArray<{ sourceType: string; label: string }> = [
  { sourceType: "rss", label: "AI Labs & Blogs" },
  { sourceType: "hf_papers", label: "HF Papers" },
  { sourceType: "hacker_news", label: "Hacker News" },
  { sourceType: "github_trending", label: "GitHub Trending" },
  { sourceType: "youtube", label: "YouTube" },
  { sourceType: "reddit", label: "Reddit" },
  { sourceType: "x_kol", label: "X Builders" },
];

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  const tagName = target.tagName.toLowerCase();
  return (
    tagName === "input" ||
    tagName === "textarea" ||
    tagName === "select" ||
    target.isContentEditable
  );
}

export function BriefFilterBar({
  briefDates,
  timezone,
  facets,
  filters,
  hasActiveFilters,
  onSelectDate,
  onSelectCategory,
  onSelectSourceType,
  onSelectSourceId,
  onSelectTag,
  onChangeQuery,
  onResetFilters,
}: BriefFilterBarProps) {
  const [searchDraft, setSearchDraft] = useState(filters.query);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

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

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent): void {
      const isCmdOrCtrlK =
        (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k";
      const isSlash =
        event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey;

      if (isCmdOrCtrlK || (isSlash && !isEditableElement(event.target))) {
        event.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const visibleSourceTypes = SOURCE_TYPE_OPTIONS.filter((opt) =>
    facets.source_types.includes(opt.sourceType),
  );
  const visibleSourceTypeLabels = new Set(visibleSourceTypes.map((opt) => opt.label));
  const visibleCategories = facets.categories.filter(
    (category) => !visibleSourceTypeLabels.has(category),
  );
  const isAllCategories = !filters.category && !filters.sourceType;

  return (
    <section
      aria-label="Daily Brief filters"
      className="px-6 py-3.5 border-b space-y-3"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      {/* Date Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="group"
          aria-label="Daily Brief dates"
          className="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={filters.date === null}
            onClick={() => onSelectDate(null)}
            className="min-h-[34px] px-3 rounded-md border text-[13px] font-medium transition-colors cursor-pointer"
            style={{
              backgroundColor:
                filters.date === null ? "var(--accent-soft)" : "var(--bg-canvas)",
              borderColor:
                filters.date === null ? "var(--accent)" : "var(--border-hairline)",
              color: filters.date === null ? "var(--accent)" : "var(--ink-secondary)",
            }}
          >
            Recent
          </button>

          {briefDates.map((bucket) => {
            const isSelected = filters.date === bucket.date;
            return (
              <button
                key={bucket.date}
                type="button"
                aria-pressed={isSelected}
                onClick={() => onSelectDate(bucket.date)}
                className="min-h-[34px] px-3 rounded-md border font-mono-tech text-[13px] inline-flex items-center gap-2 transition-colors cursor-pointer"
                style={{
                  backgroundColor: isSelected ? "var(--accent-soft)" : "var(--bg-canvas)",
                  borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
                  color: isSelected ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                <span>{bucket.date}</span>
                <span
                  className="px-1.5 py-0.5 rounded text-[13px]"
                  style={{
                    backgroundColor: isSelected ? "var(--bg-surface)" : "var(--bg-elevated)",
                    color: isSelected ? "var(--accent)" : "var(--ink-muted)",
                  }}
                >
                  {bucket.count}
                </span>
              </button>
            );
          })}
        </div>

        <span
          className="font-mono-tech text-[13px]"
          style={{ color: "var(--ink-muted)" }}
          title="Owner timezone"
        >
          {timezone}
        </span>
      </div>

      {/* Search & Filter Row */}
      <div className="flex flex-wrap items-center gap-2.5">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            onChangeQuery(searchDraft);
          }}
          className="relative flex-1 min-w-[220px]"
        >
          <Search
            size={15}
            aria-hidden="true"
            className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
            style={{ color: "var(--ink-muted)" }}
          />
          <input
            ref={searchInputRef}
            type="search"
            aria-label="Search articles"
            value={searchDraft}
            maxLength={200}
            onChange={(event) => setSearchDraft(event.target.value)}
            placeholder="Search articles, summaries, tags..."
            className="w-full min-h-[38px] pl-9 pr-20 rounded-md border text-[13px] focus:outline-none"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          />
          <div className="absolute right-2.5 top-1/2 -translate-y-1/2 flex items-center gap-1.5">
            {searchDraft && (
              <button
                type="button"
                aria-label="Clear search"
                onClick={() => {
                  setSearchDraft("");
                  onChangeQuery("");
                }}
                className="p-1 rounded hover:opacity-80 cursor-pointer"
                style={{ color: "var(--ink-muted)" }}
              >
                <X size={14} aria-hidden="true" />
              </button>
            )}
            <kbd
              aria-hidden="true"
              className="font-mono-tech text-[13px] px-1.5 py-0.5 rounded border"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--ink-muted)",
              }}
            >
              ⌘K
            </kbd>
          </div>
        </form>

        <select
          aria-label="Filter by source"
          value={filters.sourceId ?? ""}
          onChange={(event) => onSelectSourceId(event.target.value || null)}
          className="min-h-[38px] px-3 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <option value="">All sources</option>
          {facets.sources.map((source) => (
            <option key={source.id} value={source.id}>
              {source.name}
            </option>
          ))}
        </select>

        <select
          aria-label="Filter by tag"
          value={filters.tag ?? ""}
          onChange={(event) => onSelectTag(event.target.value || null)}
          className="min-h-[38px] px-3 rounded-md border text-[13px] cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-primary)",
          }}
        >
          <option value="">All tags</option>
          {facets.tags.map((tag) => (
            <option key={tag} value={tag}>
              {tag}
            </option>
          ))}
        </select>

        {hasActiveFilters && (
          <button
            type="button"
            onClick={() => {
              setSearchDraft("");
              onResetFilters();
            }}
            className="ob-btn ob-btn-secondary min-h-[38px] px-3 text-[13px]"
          >
            Clear filters
          </button>
        )}
      </div>

      {/* Category & Source Type Pills */}
      {(visibleCategories.length > 0 || visibleSourceTypes.length > 0) && (
        <div
          role="group"
          aria-label="Source categories"
          className="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={isAllCategories}
            onClick={() => {
              onSelectCategory(null);
              onSelectSourceType(null);
            }}
            className="min-h-[32px] px-2.5 rounded-md border text-[13px] transition-colors cursor-pointer"
            style={{
              backgroundColor: isAllCategories ? "var(--accent-soft)" : "transparent",
              borderColor: isAllCategories ? "var(--accent)" : "var(--border-hairline)",
              color: isAllCategories ? "var(--accent)" : "var(--ink-muted)",
            }}
          >
            All
          </button>

          {visibleSourceTypes.map(({ sourceType, label }) => {
            const isSelected = filters.sourceType === sourceType;
            return (
              <button
                key={sourceType}
                type="button"
                aria-pressed={isSelected}
                onClick={() => {
                  onSelectCategory(null);
                  onSelectSourceType(isSelected ? null : sourceType);
                }}
                className="min-h-[32px] px-2.5 rounded-md border text-[13px] transition-colors cursor-pointer"
                style={{
                  backgroundColor: isSelected ? "var(--accent-soft)" : "transparent",
                  borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
                  color: isSelected ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                {label}
              </button>
            );
          })}

          {visibleSourceTypes.length > 0 && visibleCategories.length > 0 && (
            <span
              aria-hidden="true"
              className="w-px h-5 mx-1"
              style={{ backgroundColor: "var(--border-hairline)" }}
            />
          )}

          {visibleCategories.map((category) => {
            const isSelected = filters.category === category;
            return (
              <button
                key={category}
                type="button"
                aria-pressed={isSelected}
                onClick={() => {
                  onSelectSourceType(null);
                  onSelectCategory(isSelected ? null : category);
                }}
                className="min-h-[32px] px-2.5 rounded-md border text-[13px] transition-colors cursor-pointer"
                style={{
                  backgroundColor: isSelected ? "var(--accent-soft)" : "transparent",
                  borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
                  color: isSelected ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                {category}
              </button>
            );
          })}
        </div>
      )}
    </section>
  );
}
