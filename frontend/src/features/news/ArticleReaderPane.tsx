import { ExternalLink, X } from "lucide-react";
import type { ArticleSummary } from "./types";

interface ArticleReaderPaneProps {
  article: ArticleSummary | null;
  onClose?: () => void;
}

export function ArticleReaderPane({ article, onClose }: ArticleReaderPaneProps) {
  const paneVisibility = article ? "flex" : "hidden lg:flex";

  return (
    <aside
      aria-label="Article Reader"
      className={`${paneVisibility} flex-col border-t lg:border-t-0 lg:border-l p-6`}
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      <div
        className="flex items-center justify-between pb-4 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <p className="font-mono-tech text-[13px] font-medium m-0" style={{ color: "var(--ink-muted)" }}>
          Article Reader
        </p>
        {article && onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close reader"
            className="ob-btn ob-btn-secondary lg:hidden min-h-[36px] px-2.5 text-[13px]"
          >
            <X size={14} aria-hidden="true" />
            <span>Close</span>
          </button>
        )}
      </div>

      {article === null ? (
        <div className="flex-1 flex items-center justify-center">
          <div className="max-w-[42ch] space-y-2">
            <h2 className="text-[16px] font-medium m-0">Nothing selected</h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
              Select an article from your Daily Brief to inspect source provenance and Vietnamese
              takeaways.
            </p>
          </div>
        </div>
      ) : (
        <article className="py-5 space-y-5 max-w-[65ch]">
          <div className="space-y-2">
            <p className="font-mono-tech text-[13px] m-0" style={{ color: "var(--ink-muted)" }}>
              {article.source_name} · Score {article.importance_score}/10
            </p>
            <h2 className="text-[19px] font-semibold leading-snug m-0">{article.title}</h2>
          </div>

          {article.tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {article.tags.map((tag) => (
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

          <div
            className="space-y-3 pt-2 border-t"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <p className="text-[15px] leading-relaxed m-0" style={{ color: "var(--ink-primary)" }}>
              {article.summary}
            </p>
            {article.long_summary && (
              <div
                className="p-4 rounded-md border text-[14px] leading-relaxed whitespace-pre-line"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-secondary)",
                }}
              >
                {article.long_summary}
              </div>
            )}
          </div>

          <div className="pt-2">
            <a
              href={article.canonical_url}
              target="_blank"
              rel="noopener noreferrer"
              className="ob-btn ob-btn-secondary inline-flex"
            >
              <span>Read original source</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
          </div>
        </article>
      )}
    </aside>
  );
}
