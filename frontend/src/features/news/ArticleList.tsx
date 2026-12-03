import type { ArticleSummary } from "./types";

interface ArticleListProps {
  articles: ArticleSummary[];
  selectedArticleId: string | null;
  onSelectArticle: (articleId: string) => void;
}

function formatPublishedClock(isoString: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  return parsed.toISOString().slice(11, 16) + " UTC";
}

export function ArticleList({
  articles,
  selectedArticleId,
  onSelectArticle,
}: ArticleListProps) {
  return (
    <ul className="space-y-3 list-none p-0 m-0">
      {articles.map((article) => {
        const isSelected = article.id === selectedArticleId;
        const isHighSignal = article.importance_score >= 7;

        return (
          <li key={article.id}>
            <button
              type="button"
              aria-pressed={isSelected}
              onClick={() => onSelectArticle(article.id)}
              className="w-full text-left p-4 rounded-lg border transition-colors cursor-pointer"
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
                  {article.source_name} · {formatPublishedClock(article.published_at)}
                </span>

                <span
                  className="font-mono-tech text-[13px] font-medium px-2 py-0.5 rounded border shrink-0"
                  style={{
                    backgroundColor: isHighSignal ? "var(--accent-soft)" : "var(--bg-canvas)",
                    borderColor: isHighSignal ? "var(--accent)" : "var(--border-hairline)",
                    color: isHighSignal ? "var(--accent)" : "var(--ink-secondary)",
                  }}
                >
                  {article.importance_score}/10
                </span>
              </div>

              <h2
                className="text-[16px] font-semibold leading-snug m-0"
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
