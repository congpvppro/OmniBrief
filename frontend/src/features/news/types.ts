export interface SyncRun {
  id: string;
  trigger_type: string;
  status: string;
  fetched_count: number;
  deduplicated_count: number;
  curated_count: number;
  dropped_count: number;
  failed_count: number;
  error_summary: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ArticleSummary {
  id: string;
  source_id: string | null;
  source_type: string;
  source_name: string;
  canonical_url: string;
  title: string;
  summary: string;
  long_summary: string | null;
  tags: string[];
  importance_score: number;
  signal_heat_count: number;
  published_at: string;
  fetched_at: string;
}

export interface RelatedSource {
  source_name: string;
  url: string;
}

export interface ArticleDetail extends ArticleSummary {
  raw_content: string;
  related_sources: RelatedSource[];
}

export interface BriefDateBucket {
  date: string;
  count: number;
}

export interface BriefDatesResponse {
  timezone: string;
  dates: BriefDateBucket[];
}

export interface BriefSourceOption {
  id: string;
  name: string;
  source_type: string;
  category: string;
}

export interface BriefFacets {
  categories: string[];
  source_types: string[];
  sources: BriefSourceOption[];
  tags: string[];
}

export interface BriefFilters {
  date: string | null;
  category: string | null;
  sourceType: string | null;
  sourceId: string | null;
  tag: string | null;
  query: string;
  offset: number;
  limit: number;
}

export interface DailyBriefResponse {
  date: string;
  timezone: string;
  total: number;
  limit: number;
  offset: number;
  articles: ArticleSummary[];
  facets?: BriefFacets;
}

export interface SyncRunEnvelope {
  run: SyncRun;
}

export interface LatestSyncEnvelope {
  run: SyncRun | null;
}
