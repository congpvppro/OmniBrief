import { ChevronDown, ChevronUp, ExternalLink, Flame, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import { fetchArticleDetail } from "./api";
import { SourceSignalBadges } from "./SourceSignalBadges";
import type { ArticleDetail, ArticleSummary } from "./types";

interface ArticleReaderPaneProps {
  article: ArticleSummary | null;
  timezone?: string;
  onClose?: () => void;
  onSelectTag?: (tag: string) => void;
}

function safeExternalUrl(rawUrl: string): string | null {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}

function formatPublishedDateTime(isoString: string, timezone: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  try {
    const formatted = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).format(parsed);
    return `${formatted} (${timezone})`;
  } catch {
    return parsed.toISOString().replace("T", " ").slice(0, 16) + " UTC";
  }
}

export function ArticleReaderPane({
  article,
  timezone = "UTC",
  onClose,
  onSelectTag,
}: ArticleReaderPaneProps) {
  const paneVisibility = article ? "flex" : "hidden lg:flex";
  const [isExpanded, setIsExpanded] = useState(false);
  const [detail, setDetail] = useState<ArticleDetail | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);

  const articleId = article?.id ?? null;

  useEffect(() => {
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setIsExpanded(false);
    setDetail(null);
    setIsLoadingDetail(false);
    setDetailError(null);
  }, [articleId]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const loadFullDetail = useCallback(async (targetId: string): Promise<void> => {
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;
    setIsLoadingDetail(true);
    setDetailError(null);
    try {
      const payload = await fetchArticleDetail(targetId, controller.signal);
      if (controller.signal.aborted) {
        return;
      }
      setDetail(payload);
    } catch (error: unknown) {
      if (controller.signal.aborted) {
        return;
      }
      setDetailError(
        error instanceof ApiProblemError
          ? error.problem.detail
          : error instanceof Error
            ? error.message
            : "Unable to load full extracted content.",
      );
    } finally {
      if (!controller.signal.aborted) {
        setIsLoadingDetail(false);
      }
    }
  }, []);

  function handleToggleFullContent(): void {
    if (!article) {
      return;
    }
    const nextExpanded = !isExpanded;
    setIsExpanded(nextExpanded);
    if (nextExpanded && detail?.id !== article.id && !isLoadingDetail) {
      void loadFullDetail(article.id);
    }
  }

  const safePrimaryUrl = article ? safeExternalUrl(article.canonical_url) : null;
  const safeDiscussionUrl =
    article?.source_type === "hacker_news" && article.metadata?.discussion_url
      ? safeExternalUrl(article.metadata.discussion_url)
      : null;
  const safeArxivUrl =
    article?.source_type === "hf_papers" && article.metadata?.arxiv_url
      ? safeExternalUrl(article.metadata.arxiv_url)
      : null;
  const effectiveRelatedSources =
    article === null
      ? []
      : detail && detail.related_sources.length > 0
        ? detail.related_sources
        : article.related_sources;

  return (
    <aside
      aria-label="Article Reader"
      className={`${paneVisibility} flex-col border-t lg:border-t-0 lg:border-l p-6 overflow-y-auto`}
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      <div
        className="flex items-center justify-between pb-4 border-b"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <p
          className="font-mono-tech text-[13px] font-medium m-0"
          style={{ color: "var(--ink-muted)" }}
        >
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
            <h2 className="font-editorial text-[19px] font-medium m-0">Nothing selected</h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
              Select an article from your Daily Brief to inspect source provenance and Vietnamese
              takeaways.
            </p>
          </div>
        </div>
      ) : (
        <article className="py-5 space-y-5 max-w-[65ch]">
          <div className="space-y-2">
            <div
              className="flex flex-wrap items-center gap-2 font-mono-tech text-[13px]"
              style={{ color: "var(--ink-muted)" }}
            >
              <span>{article.source_name}</span>
              <span aria-hidden="true">·</span>
              <span>{formatPublishedDateTime(article.published_at, timezone)}</span>
              <span aria-hidden="true">·</span>
              <span>Score {article.importance_score}/10</span>
            </div>

            {article.signal_heat_count > 1 && (
              <div
                className="inline-flex items-center gap-1.5 font-mono-tech text-[13px] px-2.5 py-1 rounded border"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent)",
                  color: "var(--accent)",
                }}
              >
                <Flame size={14} aria-hidden="true" />
                <span>Signal Heat: {article.signal_heat_count} sources</span>
              </div>
            )}

            <h2 className="font-editorial text-[24px] font-medium leading-snug m-0">
              {article.title}
            </h2>
            <SourceSignalBadges article={article} showExtended />
          </div>

          {article.tags.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {article.tags.map((tag) =>
                onSelectTag ? (
                  <button
                    key={tag}
                    type="button"
                    onClick={() => onSelectTag(tag)}
                    className="font-mono-tech text-[13px] px-2 py-0.5 rounded border cursor-pointer transition-colors"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-muted)",
                    }}
                  >
                    {tag}
                  </button>
                ) : (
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
                ),
              )}
            </div>
          )}

          <div
            className="space-y-3 pt-3 border-t"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <p className="text-[15px] leading-relaxed m-0" style={{ color: "var(--ink-primary)" }}>
              {article.summary}
            </p>
            {article.long_summary && (
              <div
                className="p-4 rounded-md border space-y-2"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <p
                  className="font-mono-tech text-[13px] font-medium m-0"
                  style={{ color: "var(--accent)" }}
                >
                  Key takeaways
                </p>
                <div
                  className="text-[14px] leading-relaxed whitespace-pre-line"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  {article.long_summary}
                </div>
              </div>
            )}
          </div>

          {/* Progressive Disclosure: Full Extracted Content */}
          <div
            className="pt-3 border-t space-y-3"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <button
              type="button"
              aria-expanded={isExpanded}
              onClick={handleToggleFullContent}
              className="ob-btn ob-btn-secondary w-full justify-between text-[13px]"
            >
              <span>
                {isExpanded ? "Hide full extracted content" : "Show full extracted content"}
              </span>
              {isExpanded ? (
                <ChevronUp size={15} aria-hidden="true" />
              ) : (
                <ChevronDown size={15} aria-hidden="true" />
              )}
            </button>

            {isExpanded && (
              <div className="space-y-3">
                {isLoadingDetail ? (
                  <p
                    role="status"
                    className="font-mono-tech text-[13px] m-0"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Loading full extracted content...
                  </p>
                ) : detailError ? (
                  <div
                    role="alert"
                    className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
                    style={{
                      backgroundColor: "var(--danger-soft)",
                      borderColor: "var(--danger)",
                      color: "var(--danger)",
                    }}
                  >
                    <span>{detailError}</span>
                    <button
                      type="button"
                      onClick={() => void loadFullDetail(article.id)}
                      className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
                    >
                      Retry
                    </button>
                  </div>
                ) : detail ? (
                  <div
                    className="p-4 rounded-md border text-[14px] leading-relaxed whitespace-pre-line"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    {detail.raw_content || "No extracted body text available."}
                  </div>
                ) : null}
              </div>
            )}
          </div>

          {(article.signal_heat_count > 1 || effectiveRelatedSources.length > 0) && (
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
                  Additional coverage · +{Math.max(1, article.signal_heat_count - 1)}{" "}
                  {Math.max(1, article.signal_heat_count - 1) === 1 ? "source" : "sources"}
                </h3>
              </div>

              {effectiveRelatedSources.length > 0 && (
                <ul className="space-y-1.5 list-none p-0 m-0">
                  {effectiveRelatedSources.map((sibling) => {
                    const safeSiblingUrl = safeExternalUrl(sibling.canonical_url);
                    return (
                      <li key={`${sibling.source_name}-${sibling.canonical_url}`}>
                        {safeSiblingUrl ? (
                          <a
                            href={safeSiblingUrl}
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
                        ) : (
                          <span className="text-[13px]" style={{ color: "var(--ink-secondary)" }}>
                            {sibling.source_name}
                          </span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}

          {(safePrimaryUrl || safeDiscussionUrl || safeArxivUrl) && (
            <div className="pt-2 flex flex-wrap items-center gap-2.5">
              {safePrimaryUrl && (
                <a
                  href={safePrimaryUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ob-btn ob-btn-secondary inline-flex"
                >
                  <span>Read original source</span>
                  <ExternalLink size={14} aria-hidden="true" />
                </a>
              )}
              {safeDiscussionUrl && (
                <a
                  href={safeDiscussionUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ob-btn ob-btn-secondary inline-flex"
                >
                  <span>HN discussion</span>
                  <ExternalLink size={14} aria-hidden="true" />
                </a>
              )}
              {safeArxivUrl && (
                <a
                  href={safeArxivUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="ob-btn ob-btn-secondary inline-flex"
                >
                  <span>View on arXiv</span>
                  <ExternalLink size={14} aria-hidden="true" />
                </a>
              )}
            </div>
          )}
        </article>
      )}
    </aside>
  );
}
