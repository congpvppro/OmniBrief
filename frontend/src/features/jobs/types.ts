export type RoleCategory =
  | "ai_ml"
  | "backend"
  | "fullstack"
  | "frontend"
  | "data"
  | "devops_cloud"
  | "mobile"
  | "security"
  | "product_design"
  | "other";

export type WorkMode = "remote" | "hybrid" | "onsite" | "unknown";
export type SeniorityLevel = "intern" | "junior" | "mid" | "senior" | "staff_lead" | "unknown";
export type EmploymentType = "full_time" | "part_time" | "contract" | "internship" | "unknown";
export type JobPostingStatus = "new" | "saved" | "applied" | "ignored";
export type JobSyncTriggerType = "manual" | "onboarding" | "scheduled";
export type JobSyncStatus = "running" | "completed" | "partial" | "failed";
export type SalaryInterval = "yearly" | "monthly" | "weekly" | "hourly";

export interface BoardDefinition {
  id: string;
  name: string;
  track: "jobspy" | "ats" | "vietnam_native";
  region: string;
  is_available: boolean;
  enabled_by_default: boolean;
  description: string;
}

export interface OnboardingRolePreset {
  id: RoleCategory;
  label: string;
  keywords: string[];
}

export interface StarterAtsPreset {
  id: string;
  company: string;
  provider: "greenhouse" | "lever" | "ashby" | "workday" | "workable";
  ats_url: string;
}

export interface JobsBoardsMetadata {
  boards: BoardDefinition[];
  role_presets: OnboardingRolePreset[];
  ats_presets: StarterAtsPreset[];
}

export interface JobWatch {
  id: string;
  name: string;
  keywords: string[];
  location: string | null;
  country: string;
  include_remote: boolean;
  enabled_boards: string[];
  ats_urls: string[];
  results_per_board: number;
  max_age_days: number;
  is_enabled: boolean;
  last_scanned_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobWatchListResponse {
  watches: JobWatch[];
}

export interface JobSyncRun {
  id: string;
  trigger_type: JobSyncTriggerType;
  status: JobSyncStatus;
  boards_total: number;
  boards_completed: number;
  fetched_count: number;
  inserted_count: number;
  updated_count: number;
  deduped_count: number;
  pruned_count: number;
  board_results: Record<string, unknown>;
  started_at: string;
  finished_at: string | null;
  error_summary: string | null;
}

export interface JobSyncRunEnvelope {
  run: JobSyncRun;
  already_running: boolean;
}

export interface LatestJobSyncRunEnvelope {
  run: JobSyncRun | null;
}

export interface JobsOnboardingPayload {
  roles: RoleCategory[];
  work_modes: WorkMode[];
  cities: string[];
  include_starter_ats: boolean;
  background?: boolean;
}

export interface JobsOnboardingResponse {
  watches: JobWatch[];
  sync: JobSyncRunEnvelope;
}

export interface SeenSourceEntry {
  board: string;
  external_id: string | null;
  apply_url: string;
  seen_at: string;
  ats_board_url?: string | null;
}

export interface JobPosting {
  id: string;
  primary_board: string;
  external_id: string | null;
  apply_url: string;
  title: string;
  company: string;
  location_raw: string | null;
  country: string | null;
  city: string | null;
  role_category: RoleCategory;
  work_mode: WorkMode;
  seniority: SeniorityLevel;
  employment_type: EmploymentType;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_interval: SalaryInterval | null;
  salary_raw: string | null;
  source_tags: string[];
  labels: string[];
  skills: string[];
  description_clean: string;
  seen_sources: SeenSourceEntry[];
  status: JobPostingStatus;
  is_expired: boolean;
  expires_at: string | null;
  posted_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
}

export interface JobPostingListResponse {
  postings: JobPosting[];
  total: number;
  limit: number;
  offset: number;
}

export type JobPostingSort = "newest" | "salary_desc";

export interface JobFacetCount {
  value: string;
  count: number;
}

export interface JobPostingFacets {
  role_categories: JobFacetCount[];
  work_modes: JobFacetCount[];
  seniorities: JobFacetCount[];
  boards: JobFacetCount[];
  top_labels: JobFacetCount[];
  top_skills: JobFacetCount[];
}

export interface JobPostingFilters {
  status: JobPostingStatus | null;
  includeExpired: boolean;
  roleCategory: RoleCategory | null;
  workMode: WorkMode | null;
  seniority: SeniorityLevel | null;
  board: string | null;
  label: string | null;
  skill: string | null;
  salaryDisclosed: boolean;
  query: string;
  sort: JobPostingSort;
  limit: number;
  offset: number;
}

export interface CreateJobWatchPayload {
  name: string;
  keywords: string[];
  location?: string | null;
  country?: string;
  include_remote?: boolean;
  enabled_boards?: string[];
  ats_urls?: string[];
  results_per_board?: number;
  max_age_days?: number;
  is_enabled?: boolean;
}

export type UpdateJobWatchPayload = Partial<CreateJobWatchPayload>;
