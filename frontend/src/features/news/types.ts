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
  queued_count?: number;
  processed_count?: number;
  progress_stage?: string | null;
}

export interface RelatedSource {
  source_name: string;
  canonical_url: string;
  url?: string;
  source_type?: string;
  title?: string;
}

export interface ArticleMetadata {
  points?: number;
  comments?: number;
  upvotes?: number;
  stars?: number;
  stars_today?: number;
  forks?: number;
  language?: string;
  discussion_url?: string;
  paper_id?: string;
  arxiv_url?: string;
  repo_full_name?: string;
  authors?: string[];
  views?: number;
  channel_name?: string;
  has_transcript?: boolean;
  transcript_language?: string;
  video_id?: string;
  subreddit?: string;
  score?: number;
  fetch_mode?: string;
  handle?: string;
  tweet_id?: string;
  likes?: number;
  reposts?: number;
  replies?: number;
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
  related_sources: RelatedSource[];
  metadata?: ArticleMetadata;
  published_at: string;
  fetched_at: string;
}

export interface ArticleDetail extends ArticleSummary {
  raw_content: string;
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
  already_running: boolean;
}

export interface LatestSyncEnvelope {
  run: SyncRun | null;
}

export interface SourceItem {
  id: string;
  name: string;
  source_type: string;
  url: string;
  category: string;
  is_enabled: boolean;
  is_custom: boolean;
  last_fetched_at: string | null;
}

export interface SourceListResponse {
  sources: SourceItem[];
  total: number;
}

export type ConfigurableSourceType = "rss" | "youtube" | "reddit" | "x_kol";

export interface CreateSourcePayload {
  name: string;
  url: string;
  category?: string;
  source_type?: ConfigurableSourceType;
}

export interface UpdateSourcePayload {
  name?: string;
  url?: string;
  category?: string;
  is_enabled?: boolean;
}

export type ScraperProvider = "x" | "reddit";
export type CredentialStatus = "connected" | "reauth_required" | "not_configured";

export interface ScraperCredentialItem {
  provider: ScraperProvider;
  status: CredentialStatus;
  status_detail: string | null;
  cookie_count: number;
  last_verified_at: string | null;
  updated_at: string | null;
}

export interface ScraperCredentialListResponse {
  credentials: ScraperCredentialItem[];
}

export interface ScraperCookieInput {
  name: string;
  value: string;
  domain?: string;
  path?: string;
}

export interface UpsertScraperCredentialPayload {
  auth_token?: string;
  ct0?: string;
  cookies?: ScraperCookieInput[];
}
