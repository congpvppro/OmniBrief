import { apiRequest } from "../../shared/api/client";
import type {
  ArticleSummary,
  CreateSourcePayload,
  DailyBriefResponse,
  LatestSyncEnvelope,
  RelatedSource,
  SourceItem,
  SourceListResponse,
  SyncRun,
  SyncRunEnvelope,
  UpdateSourcePayload,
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
  };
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
  const related_sources: RelatedSource[] = Array.isArray(raw.related_sources)
    ? raw.related_sources.flatMap((entry) => {
        if (
          isRecord(entry) &&
          typeof entry.source_name === "string" &&
          typeof entry.canonical_url === "string"
        ) {
          return [
            {
              source_name: entry.source_name,
              canonical_url: entry.canonical_url,
              ...(typeof entry.source_type === "string"
                ? { source_type: entry.source_type }
                : {}),
              ...(typeof entry.title === "string" ? { title: entry.title } : {}),
            },
          ];
        }
        return [];
      })
    : [];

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
    published_at: typeof raw.published_at === "string" ? raw.published_at : "",
    fetched_at: typeof raw.fetched_at === "string" ? raw.fetched_at : "",
  };
}

function parseDailyBriefResponse(payload: unknown): DailyBriefResponse {
  if (!isRecord(payload) || !Array.isArray(payload.articles)) {
    throw new Error("Invalid DailyBrief contract returned by API.");
  }
  return {
    date: typeof payload.date === "string" ? payload.date : "",
    timezone: typeof payload.timezone === "string" ? payload.timezone : "UTC",
    total: typeof payload.total === "number" ? payload.total : payload.articles.length,
    limit: typeof payload.limit === "number" ? payload.limit : 50,
    offset: typeof payload.offset === "number" ? payload.offset : 0,
    articles: payload.articles.map(parseArticleSummary),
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
  return { run: parseSyncRun(payload.run) };
}

export async function fetchDailyBrief(signal?: AbortSignal): Promise<DailyBriefResponse> {
  return apiRequest("/api/v1/news/brief", { method: "GET", signal }, parseDailyBriefResponse);
}

export async function fetchLatestSyncRun(signal?: AbortSignal): Promise<LatestSyncEnvelope> {
  return apiRequest("/api/v1/news/sync/latest", { method: "GET", signal }, parseLatestSyncEnvelope);
}

export async function triggerManualSync(): Promise<SyncRunEnvelope> {
  return apiRequest("/api/v1/news/sync", { method: "POST" }, parseSyncRunEnvelope);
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
