import { apiRequest } from "../../shared/api/client";
import type {
  BoardDefinition,
  CreateJobWatchPayload,
  EmploymentType,
  JobFacetCount,
  JobPosting,
  JobPostingFacets,
  JobPostingFilters,
  JobPostingListResponse,
  JobPostingStatus,
  JobsBoardsMetadata,
  JobsOnboardingPayload,
  JobsOnboardingResponse,
  JobSyncRun,
  JobSyncRunEnvelope,
  JobSyncStatus,
  JobSyncTriggerType,
  JobWatch,
  JobWatchListResponse,
  LatestJobSyncRunEnvelope,
  OnboardingRolePreset,
  RoleCategory,
  SalaryInterval,
  SeniorityLevel,
  StarterAtsPreset,
  UpdateJobWatchPayload,
  WorkMode,
} from "./types";

const ROLE_CATEGORIES: readonly RoleCategory[] = [
  "ai_ml",
  "backend",
  "fullstack",
  "frontend",
  "data",
  "devops_cloud",
  "mobile",
  "security",
  "product_design",
  "other",
];
const WORK_MODES: readonly WorkMode[] = ["remote", "hybrid", "onsite", "unknown"];
const SENIORITY_LEVELS: readonly SeniorityLevel[] = [
  "intern",
  "junior",
  "mid",
  "senior",
  "staff_lead",
  "unknown",
];
const EMPLOYMENT_TYPES: readonly EmploymentType[] = [
  "full_time",
  "part_time",
  "contract",
  "internship",
  "unknown",
];
const SALARY_INTERVALS: readonly SalaryInterval[] = ["yearly", "monthly", "weekly", "hourly"];
const POSTING_STATUSES: readonly JobPostingStatus[] = ["new", "saved", "applied", "ignored"];
const SYNC_TRIGGER_TYPES: readonly JobSyncTriggerType[] = ["manual", "onboarding", "scheduled"];
const SYNC_STATUSES: readonly JobSyncStatus[] = ["running", "completed", "partial", "failed"];
const BOARD_TRACKS: readonly BoardDefinition["track"][] = ["jobspy", "ats", "vietnam_native"];
const ATS_PROVIDERS: readonly StarterAtsPreset["provider"][] = [
  "greenhouse",
  "lever",
  "ashby",
  "workday",
  "workable",
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseStringArray(raw: unknown): string[] {
  return Array.isArray(raw) ? raw.filter((item): item is string => typeof item === "string") : [];
}

function parseEnum<T extends string>(
  raw: unknown,
  allowed: readonly T[],
  errorMessage: string,
): T {
  if (typeof raw !== "string") {
    throw new Error(errorMessage);
  }
  const match = allowed.find((candidate) => candidate === raw);
  if (match === undefined) {
    throw new Error(errorMessage);
  }
  return match;
}

function parseOptionalEnum<T extends string>(
  raw: unknown,
  allowed: readonly T[],
  fallback: T,
  errorMessage: string,
): T {
  if (raw === undefined || raw === null) {
    return fallback;
  }
  return parseEnum(raw, allowed, errorMessage);
}

function parseNullableEnum<T extends string>(
  raw: unknown,
  allowed: readonly T[],
  errorMessage: string,
): T | null {
  if (raw === undefined || raw === null) {
    return null;
  }
  return parseEnum(raw, allowed, errorMessage);
}

function parseJobWatch(raw: unknown): JobWatch {
  if (!isRecord(raw) || typeof raw.id !== "string" || typeof raw.name !== "string") {
    throw new Error("Invalid JobWatch contract returned by API.");
  }
  return {
    id: raw.id,
    name: raw.name,
    keywords: parseStringArray(raw.keywords),
    location: typeof raw.location === "string" ? raw.location : null,
    country: typeof raw.country === "string" ? raw.country : "Vietnam",
    include_remote: Boolean(raw.include_remote),
    enabled_boards: parseStringArray(raw.enabled_boards),
    ats_urls: parseStringArray(raw.ats_urls),
    results_per_board: typeof raw.results_per_board === "number" ? raw.results_per_board : 25,
    max_age_days: typeof raw.max_age_days === "number" ? raw.max_age_days : 21,
    is_enabled: Boolean(raw.is_enabled),
    last_scanned_at: typeof raw.last_scanned_at === "string" ? raw.last_scanned_at : null,
    created_at: typeof raw.created_at === "string" ? raw.created_at : "",
    updated_at: typeof raw.updated_at === "string" ? raw.updated_at : "",
  };
}

function parseJobSyncRun(raw: unknown): JobSyncRun {
  if (!isRecord(raw) || typeof raw.id !== "string" || typeof raw.started_at !== "string") {
    throw new Error("Invalid JobSyncRun contract returned by API.");
  }
  const triggerType = parseEnum(
    raw.trigger_type,
    SYNC_TRIGGER_TYPES,
    "Invalid JobSyncRun contract returned by API.",
  );
  const status = parseEnum(
    raw.status,
    SYNC_STATUSES,
    "Invalid JobSyncRun contract returned by API.",
  );
  return {
    id: raw.id,
    trigger_type: triggerType,
    status,
    boards_total: typeof raw.boards_total === "number" ? raw.boards_total : 0,
    boards_completed: typeof raw.boards_completed === "number" ? raw.boards_completed : 0,
    fetched_count: typeof raw.fetched_count === "number" ? raw.fetched_count : 0,
    inserted_count: typeof raw.inserted_count === "number" ? raw.inserted_count : 0,
    updated_count: typeof raw.updated_count === "number" ? raw.updated_count : 0,
    deduped_count: typeof raw.deduped_count === "number" ? raw.deduped_count : 0,
    pruned_count: typeof raw.pruned_count === "number" ? raw.pruned_count : 0,
    board_results: isRecord(raw.board_results) ? raw.board_results : {},
    started_at: raw.started_at,
    finished_at: typeof raw.finished_at === "string" ? raw.finished_at : null,
    error_summary: typeof raw.error_summary === "string" ? raw.error_summary : null,
  };
}

function parseJobPosting(raw: unknown): JobPosting {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.title !== "string" ||
    typeof raw.company !== "string" ||
    typeof raw.apply_url !== "string"
  ) {
    throw new Error("Invalid JobPosting contract returned by API.");
  }
  const applyUrl = raw.apply_url;
  const seenSources = Array.isArray(raw.seen_sources)
    ? raw.seen_sources
        .filter((entry): entry is Record<string, unknown> => isRecord(entry))
        .map((entry) => ({
          board: typeof entry.board === "string" ? entry.board : "unknown",
          external_id: typeof entry.external_id === "string" ? entry.external_id : null,
          apply_url: typeof entry.apply_url === "string" ? entry.apply_url : applyUrl,
          seen_at: typeof entry.seen_at === "string" ? entry.seen_at : "",
          ats_board_url: typeof entry.ats_board_url === "string" ? entry.ats_board_url : null,
        }))
    : [];

  return {
    id: raw.id,
    primary_board: typeof raw.primary_board === "string" ? raw.primary_board : "linkedin",
    external_id: typeof raw.external_id === "string" ? raw.external_id : null,
    apply_url: applyUrl,
    title: raw.title,
    company: raw.company,
    location_raw: typeof raw.location_raw === "string" ? raw.location_raw : null,
    country: typeof raw.country === "string" ? raw.country : null,
    city: typeof raw.city === "string" ? raw.city : null,
    role_category: parseOptionalEnum(
      raw.role_category,
      ROLE_CATEGORIES,
      "other",
      "Invalid JobPosting contract returned by API.",
    ),
    work_mode: parseOptionalEnum(
      raw.work_mode,
      WORK_MODES,
      "unknown",
      "Invalid JobPosting contract returned by API.",
    ),
    seniority: parseOptionalEnum(
      raw.seniority,
      SENIORITY_LEVELS,
      "unknown",
      "Invalid JobPosting contract returned by API.",
    ),
    employment_type: parseOptionalEnum(
      raw.employment_type,
      EMPLOYMENT_TYPES,
      "unknown",
      "Invalid JobPosting contract returned by API.",
    ),
    salary_min: typeof raw.salary_min === "number" ? raw.salary_min : null,
    salary_max: typeof raw.salary_max === "number" ? raw.salary_max : null,
    salary_currency: typeof raw.salary_currency === "string" ? raw.salary_currency : null,
    salary_interval: parseNullableEnum(
      raw.salary_interval,
      SALARY_INTERVALS,
      "Invalid JobPosting contract returned by API.",
    ),
    salary_raw: typeof raw.salary_raw === "string" ? raw.salary_raw : null,
    source_tags: parseStringArray(raw.source_tags),
    labels: parseStringArray(raw.labels),
    skills: parseStringArray(raw.skills),
    description_clean: typeof raw.description_clean === "string" ? raw.description_clean : "",
    seen_sources: seenSources,
    status: parseOptionalEnum(
      raw.status,
      POSTING_STATUSES,
      "new",
      "Invalid JobPosting contract returned by API.",
    ),
    is_expired: Boolean(raw.is_expired),
    expires_at: typeof raw.expires_at === "string" ? raw.expires_at : null,
    posted_at: typeof raw.posted_at === "string" ? raw.posted_at : null,
    first_seen_at: typeof raw.first_seen_at === "string" ? raw.first_seen_at : "",
    last_seen_at: typeof raw.last_seen_at === "string" ? raw.last_seen_at : "",
  };
}

function parseBoardDefinition(raw: unknown): BoardDefinition {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.name !== "string" ||
    typeof raw.region !== "string" ||
    typeof raw.is_available !== "boolean" ||
    typeof raw.enabled_by_default !== "boolean" ||
    typeof raw.description !== "string"
  ) {
    throw new Error("Invalid BoardDefinition contract returned by API.");
  }
  return {
    id: raw.id,
    name: raw.name,
    track: parseEnum(raw.track, BOARD_TRACKS, "Invalid BoardDefinition contract returned by API."),
    region: raw.region,
    is_available: raw.is_available,
    enabled_by_default: raw.enabled_by_default,
    description: raw.description,
  };
}

function parseOnboardingRolePreset(raw: unknown): OnboardingRolePreset {
  if (
    !isRecord(raw) ||
    typeof raw.label !== "string" ||
    !Array.isArray(raw.keywords) ||
    raw.keywords.some((kw) => typeof kw !== "string")
  ) {
    throw new Error("Invalid OnboardingRolePreset contract returned by API.");
  }
  return {
    id: parseEnum(
      raw.id,
      ROLE_CATEGORIES,
      "Invalid OnboardingRolePreset contract returned by API.",
    ),
    label: raw.label,
    keywords: parseStringArray(raw.keywords),
  };
}

function parseStarterAtsPreset(raw: unknown): StarterAtsPreset {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.company !== "string" ||
    typeof raw.ats_url !== "string"
  ) {
    throw new Error("Invalid StarterAtsPreset contract returned by API.");
  }
  return {
    id: raw.id,
    company: raw.company,
    provider: parseEnum(
      raw.provider,
      ATS_PROVIDERS,
      "Invalid StarterAtsPreset contract returned by API.",
    ),
    ats_url: raw.ats_url,
  };
}

function parseBoardsMetadata(raw: unknown): JobsBoardsMetadata {
  if (
    !isRecord(raw) ||
    !Array.isArray(raw.boards) ||
    !Array.isArray(raw.role_presets) ||
    !Array.isArray(raw.ats_presets)
  ) {
    throw new Error("Invalid JobsBoardsMetadata contract returned by API.");
  }
  return {
    boards: raw.boards.map(parseBoardDefinition),
    role_presets: raw.role_presets.map(parseOnboardingRolePreset),
    ats_presets: raw.ats_presets.map(parseStarterAtsPreset),
  };
}

function parseWatchList(raw: unknown): JobWatchListResponse {
  if (!isRecord(raw) || !Array.isArray(raw.watches)) {
    throw new Error("Invalid JobWatchListResponse contract returned by API.");
  }
  return {
    watches: raw.watches.map(parseJobWatch),
  };
}

function parseSyncRunEnvelope(raw: unknown): JobSyncRunEnvelope {
  if (!isRecord(raw)) {
    throw new Error("Invalid JobSyncRunEnvelope contract returned by API.");
  }
  return {
    run: parseJobSyncRun(raw.run),
    already_running: Boolean(raw.already_running),
  };
}

function parseLatestSyncRunEnvelope(raw: unknown): LatestJobSyncRunEnvelope {
  if (!isRecord(raw)) {
    throw new Error("Invalid LatestJobSyncRunEnvelope contract returned by API.");
  }
  return {
    run: raw.run === null || raw.run === undefined ? null : parseJobSyncRun(raw.run),
  };
}

function parseOnboardingResponse(raw: unknown): JobsOnboardingResponse {
  if (!isRecord(raw) || !Array.isArray(raw.watches)) {
    throw new Error("Invalid JobsOnboardingResponse contract returned by API.");
  }
  return {
    watches: raw.watches.map(parseJobWatch),
    sync: parseSyncRunEnvelope(raw.sync),
  };
}

function parseJobPostingList(raw: unknown): JobPostingListResponse {
  if (
    !isRecord(raw) ||
    !Array.isArray(raw.postings) ||
    typeof raw.total !== "number" ||
    typeof raw.limit !== "number" ||
    typeof raw.offset !== "number"
  ) {
    throw new Error("Invalid JobPostingListResponse contract returned by API.");
  }
  return {
    postings: raw.postings.map(parseJobPosting),
    total: raw.total,
    limit: raw.limit,
    offset: raw.offset,
  };
}

function parseFacetCountArray(raw: unknown): JobFacetCount[] {
  if (!Array.isArray(raw)) {
    throw new Error("Invalid JobPostingFacets contract returned by API.");
  }
  return raw
    .filter((entry): entry is Record<string, unknown> => isRecord(entry))
    .map((entry) => ({
      value: typeof entry.value === "string" ? entry.value : "",
      count: typeof entry.count === "number" ? entry.count : 0,
    }))
    .filter((entry) => entry.value.length > 0);
}

function parseJobPostingFacets(raw: unknown): JobPostingFacets {
  if (!isRecord(raw)) {
    throw new Error("Invalid JobPostingFacets contract returned by API.");
  }
  return {
    role_categories: parseFacetCountArray(raw.role_categories),
    work_modes: parseFacetCountArray(raw.work_modes),
    seniorities: parseFacetCountArray(raw.seniorities),
    boards: parseFacetCountArray(raw.boards),
    top_labels: parseFacetCountArray(raw.top_labels),
    top_skills: parseFacetCountArray(raw.top_skills),
  };
}

export async function fetchJobsBoards(signal?: AbortSignal): Promise<JobsBoardsMetadata> {
  return apiRequest("/api/v1/jobs/boards", { method: "GET", signal }, parseBoardsMetadata);
}

export async function fetchJobWatches(signal?: AbortSignal): Promise<JobWatchListResponse> {
  return apiRequest("/api/v1/jobs/watches", { method: "GET", signal }, parseWatchList);
}

export async function submitJobsOnboarding(
  payload: JobsOnboardingPayload,
): Promise<JobsOnboardingResponse> {
  return apiRequest(
    "/api/v1/jobs/watches/onboarding",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
    parseOnboardingResponse,
  );
}

export async function triggerJobsSync(
  background = true,
  watchId?: string,
): Promise<JobSyncRunEnvelope> {
  return apiRequest(
    "/api/v1/jobs/sync",
    {
      method: "POST",
      body: JSON.stringify({ watch_id: watchId ?? null, background }),
    },
    parseSyncRunEnvelope,
  );
}

export async function fetchLatestJobsSync(
  signal?: AbortSignal,
): Promise<LatestJobSyncRunEnvelope> {
  return apiRequest(
    "/api/v1/jobs/sync/latest",
    { method: "GET", signal },
    parseLatestSyncRunEnvelope,
  );
}

export async function fetchJobPostings(
  params: Partial<JobPostingFilters>,
  signal?: AbortSignal,
): Promise<JobPostingListResponse> {
  const search = new URLSearchParams();
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.includeExpired) {
    search.set("include_expired", "true");
  }
  if (params.roleCategory) {
    search.set("role_category", params.roleCategory);
  }
  if (params.workMode) {
    search.set("work_mode", params.workMode);
  }
  if (params.seniority) {
    search.set("seniority", params.seniority);
  }
  if (params.board) {
    search.set("board", params.board);
  }
  if (params.label) {
    search.set("label", params.label);
  }
  if (params.skill) {
    search.set("skill", params.skill);
  }
  if (params.salaryDisclosed) {
    search.set("salary_disclosed", "true");
  }
  if (params.query && params.query.trim()) {
    search.set("q", params.query.trim());
  }
  if (params.sort) {
    search.set("sort", params.sort);
  }
  search.set("limit", String(params.limit ?? 24));
  search.set("offset", String(params.offset ?? 0));
  return apiRequest(
    `/api/v1/jobs/postings?${search.toString()}`,
    { method: "GET", signal },
    parseJobPostingList,
  );
}

export async function fetchJobPostingFacets(
  params: {
    status?: JobPostingStatus | null;
    includeExpired?: boolean;
  },
  signal?: AbortSignal,
): Promise<JobPostingFacets> {
  const search = new URLSearchParams();
  if (params.status) {
    search.set("status", params.status);
  }
  if (params.includeExpired) {
    search.set("include_expired", "true");
  }
  const qs = search.toString();
  return apiRequest(
    qs ? `/api/v1/jobs/postings/facets?${qs}` : "/api/v1/jobs/postings/facets",
    { method: "GET", signal },
    parseJobPostingFacets,
  );
}

export async function fetchJobPostingDetail(
  postingId: string,
  signal?: AbortSignal,
): Promise<JobPosting> {
  return apiRequest(
    `/api/v1/jobs/postings/${encodeURIComponent(postingId)}`,
    { method: "GET", signal },
    parseJobPosting,
  );
}

export async function createJobWatch(payload: CreateJobWatchPayload): Promise<JobWatch> {
  return apiRequest(
    "/api/v1/jobs/watches",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
    parseJobWatch,
  );
}

export async function updateJobWatch(
  watchId: string,
  payload: UpdateJobWatchPayload,
): Promise<JobWatch> {
  return apiRequest(
    `/api/v1/jobs/watches/${encodeURIComponent(watchId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(payload),
    },
    parseJobWatch,
  );
}

export async function deleteJobWatch(watchId: string): Promise<void> {
  return apiRequest(
    `/api/v1/jobs/watches/${encodeURIComponent(watchId)}`,
    {
      method: "DELETE",
    },
    () => undefined,
  );
}

export async function updateJobPostingStatus(
  postingId: string,
  status: JobPostingStatus,
): Promise<JobPosting> {
  return apiRequest(
    `/api/v1/jobs/postings/${encodeURIComponent(postingId)}/status`,
    {
      method: "PATCH",
      body: JSON.stringify({ status }),
    },
    parseJobPosting,
  );
}

export async function deleteJobPosting(postingId: string): Promise<void> {
  return apiRequest(
    `/api/v1/jobs/postings/${encodeURIComponent(postingId)}`,
    {
      method: "DELETE",
    },
    () => undefined,
  );
}
