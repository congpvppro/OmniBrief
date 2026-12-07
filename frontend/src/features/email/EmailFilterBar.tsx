import { CheckCheck, Search, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { EmailStats, EmailTopic, EmailTray, EmailTrayTab } from "./types";
import { EMAIL_TOPIC_LABELS, EMAIL_TRAY_LABELS } from "./types";

interface EmailFilterBarProps {
  activeTab: EmailTrayTab;
  activeTopic: EmailTopic | null;
  searchQuery: string;
  stats: EmailStats | null;
  activeCountInView: number;
  isMutating: boolean;
  onSelectTab: (tab: EmailTrayTab) => void;
  onSelectTopic: (topic: EmailTopic | null) => void;
  onChangeQuery: (query: string) => void;
  onMarkAllDone: (tray: EmailTray) => void;
}

const TRAY_ORDER: readonly EmailTray[] = [
  "needs_reply",
  "updates",
  "promotional",
  "sales",
  "spam",
];

const TOPIC_ORDER: readonly EmailTopic[] = ["career", "school", "finance", "general"];

function isConcreteTray(tab: EmailTrayTab): tab is EmailTray {
  return tab !== "all" && tab !== "done";
}

export function EmailFilterBar({
  activeTab,
  activeTopic,
  searchQuery,
  stats,
  activeCountInView,
  isMutating,
  onSelectTab,
  onSelectTopic,
  onChangeQuery,
  onMarkAllDone,
}: EmailFilterBarProps) {
  const [searchDraft, setSearchDraft] = useState(searchQuery);

  useEffect(() => {
    setSearchDraft(searchQuery);
  }, [searchQuery]);

  useEffect(() => {
    if (searchDraft === searchQuery) {
      return;
    }
    const timer = window.setTimeout(() => {
      onChangeQuery(searchDraft);
    }, 150);
    return () => window.clearTimeout(timer);
  }, [onChangeQuery, searchDraft, searchQuery]);

  const allActiveCount = stats
    ? stats.needs_reply +
      stats.updates +
      stats.promotional +
      stats.sales +
      stats.spam +
      stats.pending
    : activeCountInView;

  const tabs: Array<{ id: EmailTrayTab; label: string; count: number }> = [
    { id: "all", label: "All", count: allActiveCount },
    ...TRAY_ORDER.map((tray) => ({
      id: tray as EmailTrayTab,
      label: EMAIL_TRAY_LABELS[tray],
      count: stats ? stats[tray] : 0,
    })),
    { id: "done", label: "Done", count: stats ? stats.done : 0 },
  ];

  const activeTrayForBulk = isConcreteTray(activeTab) ? activeTab : null;
  const activeTrayCount = activeTrayForBulk
    ? Math.max(activeCountInView, stats?.[activeTrayForBulk] ?? 0)
    : 0;

  return (
    <section
      aria-label="Email tray and topic filters"
      className="px-6 py-3.5 border-b space-y-3"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div
          role="tablist"
          aria-label="Email trays"
          className="flex flex-wrap items-center gap-1.5"
        >
          {tabs.map((tab) => {
            const isSelected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => onSelectTab(tab.id)}
                className="min-h-[34px] px-3 rounded-md border text-[13px] font-medium inline-flex items-center gap-2 transition-colors cursor-pointer"
                style={{
                  backgroundColor: isSelected ? "var(--accent-soft)" : "var(--bg-canvas)",
                  borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
                  color: isSelected ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                <span>{tab.label}</span>
                <span
                  className="font-mono-tech text-[12px] px-1.5 py-0.2 rounded"
                  style={{
                    backgroundColor: isSelected ? "var(--bg-surface)" : "var(--bg-elevated)",
                    color: isSelected ? "var(--accent)" : "var(--ink-muted)",
                  }}
                >
                  {tab.count}
                </span>
              </button>
            );
          })}
        </div>

        {activeTrayForBulk && activeTrayCount > 0 && (
          <button
            type="button"
            disabled={isMutating}
            onClick={() => onMarkAllDone(activeTrayForBulk)}
            className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
          >
            <CheckCheck size={14} aria-hidden="true" />
            <span>Mark all done</span>
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div
          role="group"
          aria-label="Topic filters"
          className="flex flex-wrap items-center gap-1.5"
        >
          <button
            type="button"
            aria-pressed={activeTopic === null}
            onClick={() => onSelectTopic(null)}
            className="min-h-[32px] px-2.5 rounded-md border text-[13px] transition-colors cursor-pointer"
            style={{
              backgroundColor: activeTopic === null ? "var(--accent-soft)" : "transparent",
              borderColor: activeTopic === null ? "var(--accent)" : "var(--border-hairline)",
              color: activeTopic === null ? "var(--accent)" : "var(--ink-muted)",
            }}
          >
            All
          </button>
          {TOPIC_ORDER.map((topic) => {
            const isSelected = activeTopic === topic;
            return (
              <button
                key={topic}
                type="button"
                aria-pressed={isSelected}
                onClick={() => onSelectTopic(isSelected ? null : topic)}
                className="min-h-[32px] px-2.5 rounded-md border text-[13px] transition-colors cursor-pointer"
                style={{
                  backgroundColor: isSelected ? "var(--accent-soft)" : "transparent",
                  borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
                  color: isSelected ? "var(--accent)" : "var(--ink-secondary)",
                }}
              >
                {EMAIL_TOPIC_LABELS[topic]}
              </button>
            );
          })}
        </div>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            onChangeQuery(searchDraft);
          }}
          className="relative flex-1 min-w-[200px] max-w-[320px]"
        >
          <Search
            size={15}
            aria-hidden="true"
            className="absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
            style={{ color: "var(--ink-muted)" }}
          />
          <input
            type="search"
            aria-label="Search emails"
            value={searchDraft}
            maxLength={200}
            onChange={(event) => setSearchDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                if (searchDraft.length > 0 || searchQuery.length > 0) {
                  setSearchDraft("");
                  onChangeQuery("");
                }
                event.currentTarget.blur();
              }
            }}
            placeholder="Search emails..."
            className="w-full min-h-[36px] pl-9 pr-8 rounded-md border text-[13px] focus:outline-none"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-primary)",
            }}
          />
          {searchDraft && (
            <button
              type="button"
              aria-label="Clear email search"
              onClick={() => {
                setSearchDraft("");
                onChangeQuery("");
              }}
              className="absolute right-2 top-1/2 -translate-y-1/2 p-1 rounded hover:opacity-80 cursor-pointer"
              style={{ color: "var(--ink-muted)" }}
            >
              <X size={14} aria-hidden="true" />
            </button>
          )}
        </form>
      </div>
    </section>
  );
}
