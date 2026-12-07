import { apiRequest } from "../../shared/api/client";
import type {
  ArticleDetail,
  ArticleMetadata,
  ArticleSummary,
  BriefDateBucket,
  BriefDatesResponse,
  BriefFacets,
  BriefFilters,
  BriefSourceOption,
  CreateSourcePayload,
  DailyBriefResponse,
  LatestSyncEnvelope,
  RelatedSource,
  ScraperCredentialItem,
  ScraperCredentialListResponse,
  ScraperProvider,
  SourceItem,
  SourceListResponse,
  SyncRun,
  SyncRunEnvelope,
  UpdateSourcePayload,
  UpsertScraperCredentialPayload,
} from "./types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseSyncRun(raw: unknown): SyncRun {
  if (!isRecord(raw) || typeof raw.id !== "string" || typeof raw.status !== "string") {
    throw new Error("Invalid SyncRun contract returned by API.");
  }
  return {
    id: raw.id,
    trigger_type: typeof raw.trigger_type === "string" ? raw.trigger_type : "manual",
    status: raw.status,
    fetched_count: typeof raw.fetched_count === "number" ? raw.fetched_count : 0,
    deduplicated_count: typeof raw.deduplicated_count === "number" ? raw.deduplicated_count : 0,
    curated_count: typeof raw.curated_count === "number" ? raw.curated_count : 0,
    dropped_count: typeof raw.dropped_count === "number" ? raw.dropped_count : 0,
    failed_count: typeof raw.failed_count === "number" ? raw.failed_count : 0,
    error_summary: typeof raw.error_summary === "string" ? raw.error_summary : null,
    started_at: typeof raw.started_at === "string" ? raw.started_at : "",
    finished_at: typeof raw.finished_at === "string" ? raw.finished_at : null,
    queued_count: typeof raw.queued_count === "number" ? raw.queued_count : 0,
    processed_count: typeof raw.processed_count === "number" ? raw.processed_count : 0,
    progress_stage: typeof raw.progress_stage === "string" ? raw.progress_stage : null,
  };
}

function parseRelatedSources(raw: unknown): RelatedSource[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.flatMap((entry) => {
    if (!isRecord(entry) || typeof entry.source_name !== "string") {
      return [];
    }
    const canonicalUrl =
      typeof entry.canonical_url === "string"
        ? entry.canonical_url
        : typeof entry.url === "string"
          ? entry.url
          : null;
    if (!canonicalUrl) {
      return [];
    }
    return [
      {
        source_name: entry.source_name,
        canonical_url: canonicalUrl,
        ...(typeof entry.source_type === "string" ? { source_type: entry.source_type } : {}),
        ...(typeof entry.title === "string" ? { title: entry.title } : {}),
      },
    ];
  });
}

function parseArticleMetadata(raw: unknown): ArticleMetadata {
  if (!isRecord(raw)) {
    return {};
  }
  const metadata: ArticleMetadata = {};
  if (typeof raw.points === "number" && Number.isFinite(raw.points)) metadata.points = raw.points;
  if (typeof raw.comments === "number" && Number.isFinite(raw.comments)) {
    metadata.comments = raw.comments;
  }
  if (typeof raw.upvotes === "number" && Number.isFinite(raw.upvotes)) {
    metadata.upvotes = raw.upvotes;
  }
  if (typeof raw.stars === "number" && Number.isFinite(raw.stars)) metadata.stars = raw.stars;
  if (typeof raw.stars_today === "number" && Number.isFinite(raw.stars_today)) {
    metadata.stars_today = raw.stars_today;
  }
  if (typeof raw.forks === "number" && Number.isFinite(raw.forks)) metadata.forks = raw.forks;
  if (typeof raw.language === "string" && raw.language.trim()) metadata.language = raw.language;
  if (typeof raw.discussion_url === "string" && raw.discussion_url.trim()) {
    metadata.discussion_url = raw.discussion_url;
  }
  if (typeof raw.paper_id === "string" && raw.paper_id.trim()) metadata.paper_id = raw.paper_id;
  if (typeof raw.arxiv_url === "string" && raw.arxiv_url.trim()) {
    metadata.arxiv_url = raw.arxiv_url;
  }
  if (typeof raw.repo_full_name === "string" && raw.repo_full_name.trim()) {
    metadata.repo_full_name = raw.repo_full_name;
  }
  if (Array.isArray(raw.authors)) {
    metadata.authors = raw.authors.filter((a): a is string => typeof a === "string");
  }
  if (typeof raw.views === "number" && Number.isFinite(raw.views)) metadata.views = raw.views;
  if (typeof raw.channel_name === "string" && raw.channel_name.trim()) {
    metadata.channel_name = raw.channel_name;
  }
  if (typeof raw.has_transcript === "boolean") metadata.has_transcript = raw.has_transcript;
  if (typeof raw.transcript_language === "string" && raw.transcript_language.trim()) {
    metadata.transcript_language = raw.transcript_language;
  }
  if (typeof raw.video_id === "string" && raw.video_id.trim()) metadata.video_id = raw.video_id;
  if (typeof raw.subreddit === "string" && raw.subreddit.trim()) metadata.subreddit = raw.subreddit;
  if (typeof raw.score === "number" && Number.isFinite(raw.score)) metadata.score = raw.score;
  if (typeof raw.fetch_mode === "string" && raw.fetch_mode.trim()) {
    metadata.fetch_mode = raw.fetch_mode;
  }
  if (typeof raw.handle === "string" && raw.handle.trim()) metadata.handle = raw.handle;
  if (typeof raw.tweet_id === "string" && raw.tweet_id.trim()) metadata.tweet_id = raw.tweet_id;
  if (typeof raw.likes === "number" && Number.isFinite(raw.likes)) metadata.likes = raw.likes;
  if (typeof raw.reposts === "number" && Number.isFinite(raw.reposts)) {
    metadata.reposts = raw.reposts;
  }
  if (typeof raw.replies === "number" && Number.isFinite(raw.replies)) {
    metadata.replies = raw.replies;
  }
  return metadata;
}

function parseArticleSummary(raw: unknown): ArticleSummary {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.title !== "string" ||
    typeof raw.summary !== "string" ||
    typeof raw.canonical_url !== "string"
  ) {
    throw new Error("Invalid ArticleSummary contract returned by API.");
  }
  const tags = Array.isArray(raw.tags)
    ? raw.tags.filter((tag): tag is string => typeof tag === "string")
    : [];
  const related_sources = parseRelatedSources(raw.related_sources);
  const metadata = parseArticleMetadata(raw.metadata);

  return {
    id: raw.id,
    source_id: typeof raw.source_id === "string" ? raw.source_id : null,
    source_type: typeof raw.source_type === "string" ? raw.source_type : "rss",
    source_name: typeof raw.source_name === "string" ? raw.source_name : "",
    canonical_url: raw.canonical_url,
    title: raw.title,
    summary: raw.summary,
    long_summary: typeof raw.long_summary === "string" ? raw.long_summary : null,
    tags,
    importance_score: typeof raw.importance_score === "number" ? raw.importance_score : 0,
    signal_heat_count: typeof raw.signal_heat_count === "number" ? raw.signal_heat_count : 1,
    related_sources,
    metadata,
    published_at: typeof raw.published_at === "string" ? raw.published_at : "",
    fetched_at: typeof raw.fetched_at === "string" ? raw.fetched_at : "",
  };
}

function parseBriefSourceOption(raw: unknown): BriefSourceOption | null {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.name !== "string" ||
    typeof raw.source_type !== "string"
  ) {
    return null;
  }
  return {
    id: raw.id,
    name: raw.name,
    source_type: raw.source_type,
    category: typeof raw.category === "string" ? raw.category : "Other",
  };
}

function deriveFacetsFromArticles(articles: ArticleSummary[]): BriefFacets {
  const sourceTypes = Array.from(new Set(articles.map((a) => a.source_type))).sort();
  const tags = Array.from(new Set(articles.flatMap((a) => a.tags))).sort();
  const sourceMap = new Map<string, BriefSourceOption>();
  for (const article of articles) {
    if (article.source_id && !sourceMap.has(article.source_id)) {
      sourceMap.set(article.source_id, {
        id: article.source_id,
        name: article.source_name,
        source_type: article.source_type,
        category: "Other",
      });
    }
  }
  return {
    categories: [],
    source_types: sourceTypes,
    sources: Array.from(sourceMap.values()).sort((a, b) => a.name.localeCompare(b.name)),
    tags,
  };
}

function parseBriefFacets(raw: unknown, articles: ArticleSummary[]): BriefFacets {
  if (!isRecord(raw)) {
    return deriveFacetsFromArticles(articles);
  }
  const categories = Array.isArray(raw.categories)
    ? raw.categories.filter((c): c is string => typeof c === "string")
    : [];
  const sourceTypes = Array.isArray(raw.source_types)
    ? raw.source_types.filter((s): s is string => typeof s === "string")
    : [];
  const sources = Array.isArray(raw.sources)
    ? raw.sources.map(parseBriefSourceOption).filter((s): s is BriefSourceOption => s !== null)
    : [];
  const tags = Array.isArray(raw.tags)
    ? raw.tags.filter((t): t is string => typeof t === "string")
    : [];
  return {
    categories,
    source_types: sourceTypes,
    sources,
    tags,
  };
}

function parseDailyBriefResponse(payload: unknown): DailyBriefResponse {
  if (!isRecord(payload) || !Array.isArray(payload.articles)) {
    throw new Error("Invalid DailyBrief contract returned by API.");
  }
  const articles = payload.articles.map(parseArticleSummary);
  return {
    date: typeof payload.date === "string" ? payload.date : "",
    timezone: typeof payload.timezone === "string" ? payload.timezone : "UTC",
    total: typeof payload.total === "number" ? payload.total : articles.length,
    limit: typeof payload.limit === "number" ? payload.limit : 50,
    offset: typeof payload.offset === "number" ? payload.offset : 0,
    articles,
    facets: parseBriefFacets(payload.facets, articles),
  };
}

function parseBriefDatesResponse(payload: unknown): BriefDatesResponse {
  if (!isRecord(payload) || !Array.isArray(payload.dates)) {
    throw new Error("Invalid BriefDates contract returned by API.");
  }
  const dates: BriefDateBucket[] = payload.dates
    .filter((item): item is Record<string, unknown> => isRecord(item))
    .filter(
      (item): item is { date: string; count: number } =>
        typeof item.date === "string" && typeof item.count === "number",
    )
    .map((item) => ({
      date: item.date,
      count: item.count,
    }));

  return {
    timezone: typeof payload.timezone === "string" ? payload.timezone : "UTC",
    dates,
  };
}

function parseArticleDetailResponse(payload: unknown): ArticleDetail {
  const base = parseArticleSummary(payload);
  if (!isRecord(payload) || typeof payload.raw_content !== "string") {
    throw new Error("Invalid ArticleDetail contract returned by API.");
  }
  return {
    ...base,
    raw_content: payload.raw_content,
    related_sources: Array.isArray(payload.related_sources)
      ? parseRelatedSources(payload.related_sources)
      : base.related_sources,
  };
}

function parseLatestSyncEnvelope(payload: unknown): LatestSyncEnvelope {
  if (!isRecord(payload)) {
    throw new Error("Invalid LatestSync contract returned by API.");
  }
  return {
    run: payload.run ? parseSyncRun(payload.run) : null,
  };
}

function parseSyncRunEnvelope(payload: unknown): SyncRunEnvelope {
  if (!isRecord(payload) || !payload.run) {
    throw new Error("Invalid SyncRunEnvelope contract returned by API.");
  }
  return {
    run: parseSyncRun(payload.run),
    already_running: payload.already_running === true,
  };
}

export async function fetchDailyBrief(
  filters: Partial<BriefFilters> = {},
  signal?: AbortSignal,
): Promise<DailyBriefResponse> {
  const params = new URLSearchParams();
  if (filters.date) params.set("date", filters.date);
  if (filters.category) params.set("category", filters.category);
  if (filters.sourceType) params.set("source_type", filters.sourceType);
  if (filters.sourceId) params.set("source_id", filters.sourceId);
  if (filters.tag) params.set("tag", filters.tag);
  const trimmedQuery = filters.query?.trim();
  if (trimmedQuery) params.set("q", trimmedQuery.slice(0, 200));
  if (typeof filters.limit === "number") params.set("limit", String(filters.limit));
  if (typeof filters.offset === "number" && filters.offset > 0) {
    params.set("offset", String(filters.offset));
  }

  const queryString = params.toString();
  const path = queryString ? `/api/v1/news/brief?${queryString}` : "/api/v1/news/brief";
  return apiRequest(path, { method: "GET", signal }, parseDailyBriefResponse);
}

export async function fetchBriefDates(signal?: AbortSignal): Promise<BriefDatesResponse> {
  return apiRequest("/api/v1/news/brief/dates", { method: "GET", signal }, parseBriefDatesResponse);
}

export async function fetchArticleDetail(
  articleId: string,
  signal?: AbortSignal,
): Promise<ArticleDetail> {
  return apiRequest(
    `/api/v1/news/articles/${encodeURIComponent(articleId)}`,
    { method: "GET", signal },
    parseArticleDetailResponse,
  );
}

export async function fetchLatestSyncRun(signal?: AbortSignal): Promise<LatestSyncEnvelope> {
  return apiRequest("/api/v1/news/sync/latest", { method: "GET", signal }, parseLatestSyncEnvelope);
}

export async function triggerManualSync(): Promise<SyncRunEnvelope> {
  return apiRequest(
    "/api/v1/news/sync",
    {
      method: "POST",
      body: JSON.stringify({ background: true }),
    },
    parseSyncRunEnvelope,
  );
}

function parseSourceItem(raw: unknown): SourceItem {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.name !== "string" ||
    typeof raw.url !== "string"
  ) {
    throw new Error("Invalid Source contract returned by API.");
  }
  return {
    id: raw.id,
    name: raw.name,
    source_type: typeof raw.source_type === "string" ? raw.source_type : "rss",
    url: raw.url,
    category: typeof raw.category === "string" ? raw.category : "Custom RSS",
    is_enabled: typeof raw.is_enabled === "boolean" ? raw.is_enabled : true,
    is_custom: typeof raw.is_custom === "boolean" ? raw.is_custom : false,
    last_fetched_at: typeof raw.last_fetched_at === "string" ? raw.last_fetched_at : null,
  };
}

function parseSourceListResponse(payload: unknown): SourceListResponse {
  if (!isRecord(payload) || !Array.isArray(payload.sources)) {
    throw new Error("Invalid SourceList contract returned by API.");
  }
  return {
    sources: payload.sources.map(parseSourceItem),
    total: typeof payload.total === "number" ? payload.total : payload.sources.length,
  };
}

export async function fetchSources(signal?: AbortSignal): Promise<SourceListResponse> {
  return apiRequest("/api/v1/news/sources", { method: "GET", signal }, parseSourceListResponse);
}

export async function createSource(payload: CreateSourcePayload): Promise<SourceItem> {
  return apiRequest(
    "/api/v1/news/sources",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
    parseSourceItem,
  );
}

export async function updateSource(
  sourceId: string,
  payload: UpdateSourcePayload,
): Promise<SourceItem> {
  return apiRequest(
    `/api/v1/news/sources/${encodeURIComponent(sourceId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
    parseSourceItem,
  );
}

export async function deleteSource(sourceId: string): Promise<void> {
  await apiRequest(
    `/api/v1/news/sources/${encodeURIComponent(sourceId)}`,
    { method: "DELETE" },
    () => undefined,
  );
}

function parseScraperCredentialItem(raw: unknown): ScraperCredentialItem {
  if (!isRecord(raw) || (raw.provider !== "x" && raw.provider !== "reddit")) {
    throw new Error("Invalid ScraperCredential contract returned by API.");
  }
  const status =
    raw.status === "connected" || raw.status === "reauth_required"
      ? raw.status
      : "not_configured";
  return {
    provider: raw.provider,
    status,
    status_detail: typeof raw.status_detail === "string" ? raw.status_detail : null,
    cookie_count: typeof raw.cookie_count === "number" ? raw.cookie_count : 0,
    last_verified_at: typeof raw.last_verified_at === "string" ? raw.last_verified_at : null,
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : null,
  };
}

function parseScraperCredentialListResponse(payload: unknown): ScraperCredentialListResponse {
  if (!isRecord(payload) || !Array.isArray(payload.credentials)) {
    throw new Error("Invalid ScraperCredentialList contract returned by API.");
  }
  return {
    credentials: payload.credentials.map(parseScraperCredentialItem),
  };
}

export async function fetchScraperCredentials(
  signal?: AbortSignal,
): Promise<ScraperCredentialListResponse> {
  return apiRequest(
    "/api/v1/news/scraper-credentials",
    { method: "GET", signal },
    parseScraperCredentialListResponse,
  );
}

export async function saveScraperCredentials(
  provider: ScraperProvider,
  payload: UpsertScraperCredentialPayload,
): Promise<ScraperCredentialItem> {
  return apiRequest(
    `/api/v1/news/scraper-credentials/${encodeURIComponent(provider)}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    },
    parseScraperCredentialItem,
  );
}

export async function deleteScraperCredentials(provider: ScraperProvider): Promise<void> {
  await apiRequest(
    `/api/v1/news/scraper-credentials/${encodeURIComponent(provider)}`,
    { method: "DELETE" },
    () => undefined,
  );
}

export async function startInteractiveXLogin(
  timeoutSeconds = 180,
): Promise<ScraperCredentialItem> {
  return apiRequest(
    "/api/v1/news/scraper-credentials/x/interactive-login",
    {
      method: "POST",
      body: JSON.stringify({ timeout_seconds: timeoutSeconds }),
    },
    parseScraperCredentialItem,
  );
}
