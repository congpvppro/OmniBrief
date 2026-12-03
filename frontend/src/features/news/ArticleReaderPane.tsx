import { ExternalLink, Flame, X } from "lucide-react";
import type { ArticleSummary } from "./types";

interface ArticleReaderPaneProps {
  article: ArticleSummary | null;
  onClose?: () => void;
}

function safeExternalUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.toString() : "#";
  } catch {
    return "#";
  }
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
              href={safeExternalUrl(article.canonical_url)}
              target="_blank"
              rel="noopener noreferrer"
              className="ob-btn ob-btn-secondary inline-flex"
            >
              <span>Read original source</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
          </div>

          {(article.signal_heat_count > 1 || article.related_sources.length > 0) && (
            <section
              aria-label="Signal Heat sources"
              className="p-4 rounded-md border space-y-2.5"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center gap-2">
                <Flame size={14} aria-hidden="true" style={{ color: "var(--accent)" }} />
                <h3
                  className="font-mono-tech text-[13px] font-medium m-0"
                  style={{ color: "var(--ink-primary)" }}
                >
                  Signal Heat · +{Math.max(1, article.signal_heat_count - 1)}{" "}
                  {Math.max(1, article.signal_heat_count - 1) === 1 ? "source" : "sources"}
                </h3>
              </div>

              {article.related_sources.length > 0 && (
                <ul className="space-y-1.5 list-none p-0 m-0">
                  {article.related_sources.map((sibling) => (
                    <li key={sibling.canonical_url}>
                      <a
                        href={safeExternalUrl(sibling.canonical_url)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 text-[13px] underline-offset-2 hover:underline"
                        style={{ color: "var(--accent)" }}
                      >
                        <span>{sibling.source_name}</span>
                        {sibling.title && (
                          <span style={{ color: "var(--ink-muted)" }}>— {sibling.title}</span>
                        )}
                        <ExternalLink size={12} aria-hidden="true" />
                      </a>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}
        </article>
      )}
    </aside>
  );
}
