import { Flame } from "lucide-react";
import type { KeyboardEvent } from "react";
import { SourceSignalBadges } from "./SourceSignalBadges";
import type { ArticleSummary } from "./types";

interface ArticleListProps {
  articles: ArticleSummary[];
  selectedArticleId: string | null;
  timezone?: string;
  onSelectArticle: (articleId: string) => void;
  onDeselectArticle?: () => void;
}

function formatPublishedClock(isoString: string, timezone: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  try {
    const formatted = new Intl.DateTimeFormat("en-GB", {
      timeZone: timezone,
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(parsed);
    return timezone === "UTC" ? `${formatted} UTC` : formatted;
  } catch {
    return parsed.toISOString().slice(11, 16) + " UTC";
  }
}

export function ArticleList({
  articles,
  selectedArticleId,
  timezone = "UTC",
  onSelectArticle,
  onDeselectArticle,
}: ArticleListProps) {
  function handleKeyNavigation(event: KeyboardEvent<HTMLButtonElement>, index: number): void {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    event.preventDefault();
    const nextIndex =
      event.key === "ArrowDown"
        ? Math.min(index + 1, articles.length - 1)
        : Math.max(index - 1, 0);
    const nextArticle = articles[nextIndex];
    if (nextArticle) {
      onSelectArticle(nextArticle.id);
      const list = event.currentTarget.closest("ul");
      const buttons = list?.querySelectorAll<HTMLButtonElement>("button[data-article-card]");
      buttons?.[nextIndex]?.focus();
    }
  }

  return (
    <ul className="space-y-3 list-none p-0 m-0">
      {articles.map((article, index) => {
        const isSelected = article.id === selectedArticleId;
        const isHighSignal = article.importance_score >= 7;
        const additionalSources = Math.max(0, article.signal_heat_count - 1);

        return (
          <li key={article.id}>
            <button
              type="button"
              data-article-card="true"
              aria-pressed={isSelected}
              onClick={() => {
                if (isSelected && onDeselectArticle) {
                  onDeselectArticle();
                } else {
                  onSelectArticle(article.id);
                }
              }}
              onKeyDown={(event) => handleKeyNavigation(event, index)}
              className="ob-card-interactive w-full text-left p-4 rounded-xl border cursor-pointer"
              style={{
                backgroundColor: isSelected ? "var(--bg-elevated)" : "var(--bg-surface)",
                borderColor: isSelected ? "var(--accent)" : "var(--border-hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-3 mb-2">
                <span
                  className="font-mono-tech text-[13px] truncate"
                  style={{ color: "var(--ink-muted)" }}
                >
                  {article.source_name} · {formatPublishedClock(article.published_at, timezone)}
                </span>

                <div className="flex items-center gap-2 shrink-0">
                  {additionalSources > 0 && (
                    <span
                      title={`Signal Heat: covered by ${article.signal_heat_count} sources`}
                      className="inline-flex items-center gap-1 font-mono-tech text-[13px] font-medium px-2 py-0.5 rounded border"
                      style={{
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--accent)",
                        color: "var(--accent)",
                      }}
                    >
                      <Flame size={13} aria-hidden="true" />
                      <span>
                        +{additionalSources} {additionalSources === 1 ? "source" : "sources"}
                      </span>
                    </span>
                  )}

                  <span
                    className="font-mono-tech text-[13px] font-medium px-2 py-0.5 rounded border"
                    style={{
                      backgroundColor: isHighSignal ? "var(--accent-soft)" : "var(--bg-canvas)",
                      borderColor: isHighSignal ? "var(--accent)" : "var(--border-hairline)",
                      color: isHighSignal ? "var(--accent)" : "var(--ink-secondary)",
                    }}
                  >
                    {article.importance_score}/10
                  </span>
                </div>
              </div>

              <h2
                className="font-editorial text-[19px] font-medium leading-snug m-0"
                style={{ color: "var(--ink-primary)" }}
              >
                {article.title}
              </h2>

              <p
                className="text-[14px] leading-relaxed mt-2 mb-0"
                style={{ color: "var(--ink-secondary)" }}
              >
                {article.summary}
              </p>

              <SourceSignalBadges article={article} />

              {article.tags.length > 0 && (
                <div className="flex flex-wrap gap-1.5 mt-3">
                  {article.tags.slice(0, 5).map((tag) => (
                    <span
                      key={tag}
                      className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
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
            </button>
          </li>
        );
      })}
    </ul>
  );
}
