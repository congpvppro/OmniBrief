import { ArrowBigUp, Code2, Eye, FileText, GitFork, Heart, MessageSquare, Repeat2, Star } from "lucide-react";
import type { ArticleSummary } from "./types";

interface SourceSignalBadgesProps {
  article: ArticleSummary;
  showExtended?: boolean;
}

const SOURCE_TYPE_BADGE_LABELS: Record<string, string> = {
  hf_papers: "HF Papers",
  hacker_news: "Hacker News",
  github_trending: "GitHub Trending",
  youtube: "YouTube",
  reddit: "Reddit",
  x_kol: "X Builders",
};

function formatCount(value: number): string {
  return value.toLocaleString("en-US");
}

export function SourceSignalBadges({
  article,
  showExtended = false,
}: SourceSignalBadgesProps) {
  const meta = article.metadata ?? {};
  const sourceBadge = SOURCE_TYPE_BADGE_LABELS[article.source_type] ?? null;

  const hasHfSignals =
    article.source_type === "hf_papers" && typeof meta.upvotes === "number";
  const hasHnSignals =
    article.source_type === "hacker_news" &&
    (typeof meta.points === "number" || typeof meta.comments === "number");
  const hasGhSignals =
    article.source_type === "github_trending" &&
    (typeof meta.stars === "number" ||
      typeof meta.stars_today === "number" ||
      Boolean(meta.language));
  const hasYtSignals =
    article.source_type === "youtube" &&
    (Boolean(meta.has_transcript) || typeof meta.views === "number");
  const hasRedditSignals =
    article.source_type === "reddit" &&
    (Boolean(meta.subreddit) ||
      typeof meta.score === "number" ||
      typeof meta.comments === "number");
  const hasXSignals =
    article.source_type === "x_kol" &&
    (Boolean(meta.handle) || typeof meta.likes === "number" || typeof meta.reposts === "number");

  if (
    !sourceBadge &&
    !hasHfSignals &&
    !hasHnSignals &&
    !hasGhSignals &&
    !hasYtSignals &&
    !hasRedditSignals &&
    !hasXSignals
  ) {
    return null;
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5 mt-2.5">
      {sourceBadge && (
        <span
          className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-secondary)",
          }}
        >
          {sourceBadge}
        </span>
      )}

      {article.source_type === "hf_papers" && typeof meta.upvotes === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--accent)",
          }}
        >
          <ArrowBigUp size={14} aria-hidden="true" />
          <span>{formatCount(meta.upvotes)} upvotes</span>
        </span>
      )}

      {article.source_type === "hf_papers" &&
        typeof meta.comments === "number" &&
        meta.comments > 0 && (
          <span
            className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-muted)",
            }}
          >
            <MessageSquare size={13} aria-hidden="true" />
            <span>{formatCount(meta.comments)} comments</span>
          </span>
        )}

      {article.source_type === "hacker_news" && typeof meta.points === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--accent)",
          }}
        >
          <ArrowBigUp size={14} aria-hidden="true" />
          <span>{formatCount(meta.points)} pts</span>
        </span>
      )}

      {article.source_type === "hacker_news" && typeof meta.comments === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-muted)",
          }}
        >
          <MessageSquare size={13} aria-hidden="true" />
          <span>{formatCount(meta.comments)} comments</span>
        </span>
      )}

      {article.source_type === "github_trending" && meta.language && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-secondary)",
          }}
        >
          <Code2 size={13} aria-hidden="true" />
          <span>{meta.language}</span>
        </span>
      )}

      {article.source_type === "github_trending" && typeof meta.stars === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-secondary)",
          }}
        >
          <Star size={13} aria-hidden="true" />
          <span>{formatCount(meta.stars)} stars</span>
        </span>
      )}

      {article.source_type === "github_trending" &&
        typeof meta.stars_today === "number" &&
        meta.stars_today > 0 && (
          <span
            className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent)",
              color: "var(--accent)",
            }}
          >
            <span>+{formatCount(meta.stars_today)} today</span>
          </span>
        )}

      {showExtended &&
        article.source_type === "github_trending" &&
        typeof meta.forks === "number" &&
        meta.forks > 0 && (
          <span
            className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-muted)",
            }}
          >
            <GitFork size={13} aria-hidden="true" />
            <span>{formatCount(meta.forks)} forks</span>
          </span>
        )}

      {article.source_type === "youtube" && meta.has_transcript && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--accent)",
          }}
        >
          <FileText size={13} aria-hidden="true" />
          <span>Transcript</span>
        </span>
      )}

      {article.source_type === "youtube" && typeof meta.views === "number" && meta.views > 0 && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-muted)",
          }}
        >
          <Eye size={13} aria-hidden="true" />
          <span>{formatCount(meta.views)} views</span>
        </span>
      )}

      {article.source_type === "reddit" && meta.subreddit && (
        <span
          className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-secondary)",
          }}
        >
          r/{meta.subreddit}
        </span>
      )}

      {article.source_type === "reddit" && typeof meta.score === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--accent)",
          }}
        >
          <ArrowBigUp size={14} aria-hidden="true" />
          <span>{formatCount(meta.score)} pts</span>
        </span>
      )}

      {article.source_type === "reddit" && typeof meta.comments === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-muted)",
          }}
        >
          <MessageSquare size={13} aria-hidden="true" />
          <span>{formatCount(meta.comments)} comments</span>
        </span>
      )}

      {article.source_type === "x_kol" && meta.handle && (
        <span
          className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-secondary)",
          }}
        >
          @{meta.handle}
        </span>
      )}

      {article.source_type === "x_kol" && typeof meta.likes === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent)",
            color: "var(--accent)",
          }}
        >
          <Heart size={13} aria-hidden="true" />
          <span>{formatCount(meta.likes)} likes</span>
        </span>
      )}

      {article.source_type === "x_kol" && typeof meta.reposts === "number" && (
        <span
          className="inline-flex items-center gap-1 font-mono-tech text-[13px] px-2 py-0.5 rounded border"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
            color: "var(--ink-muted)",
          }}
        >
          <Repeat2 size={13} aria-hidden="true" />
          <span>{formatCount(meta.reposts)} reposts</span>
        </span>
      )}
    </div>
  );
}
