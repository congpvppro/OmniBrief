export type EmailConnectionStatus = "connected" | "needs_reauth" | "disconnected";

export type EmailSyncMode = "initial" | "new" | "older";
export type EmailSyncTriggerType = "manual_initial" | "manual_new" | "manual_older" | "scheduled";
export type EmailSyncStatus = "running" | "completed" | "failed";
export type EmailSyncPhase = "listing" | "fetching" | "done";

export interface EmailConnection {
  status: EmailConnectionStatus;
  gmail_address: string | null;
  scopes: string[];
  last_synced_at: string | null;
  last_error: string | null;
  oauth_configured: boolean;
}

export interface OAuthStartResponse {
  authorize_url: string;
}

export interface EmailSyncRun {
  id: string;
  trigger_type: EmailSyncTriggerType;
  status: EmailSyncStatus;
  phase: EmailSyncPhase;
  fetched_count: number;
  total_count: number;
  started_at: string;
  finished_at: string | null;
  error_summary: string | null;
}

export interface EmailSyncRunEnvelope {
  run: EmailSyncRun;
  already_running: boolean;
}

export interface LatestEmailSyncRunEnvelope {
  run: EmailSyncRun | null;
}

export interface EmailItem {
  id: string;
  gmail_message_id: string;
  thread_id: string;
  from_name: string;
  from_email: string;
  from_domain: string;
  subject: string;
  snippet: string;
  received_at: string;
  has_unsubscribe: boolean;
  is_reply_to_me: boolean;
  gmail_is_unread: boolean;
  is_read: boolean;
  tray: string | null;
  topic: string | null;
  urgency: number | null;
  is_handled: boolean;
  is_personal: number | null;
  low_confidence: boolean;
  is_calibrated: boolean | null;
  tray_probs: Record<string, number> | null;
}

export interface EmailDetail extends EmailItem {
  body_clean: string;
  synced_at: string | null;
}

export interface EmailListResponse {
  emails: EmailItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface EmailTriageState {
  active: boolean;
  rate_limited: boolean;
  next_retry_at: string | null;
  last_tick_at: string | null;
  run_started_at: string | null;
  run_finished_at: string | null;
  run_classified: number;
  run_failed: number;
  run_total: number;
  run_input_tokens: number;
  last_error: string | null;
  updated_at: string;
}

export interface EmailStats {
  needs_reply: number;
  updates: number;
  promotional: number;
  sales: number;
  spam: number;
  pending: number;
  done: number;
  classified: number;
  corrected: number;
  agreement: number | null;
  estimated_usd: number;
  total_input_tokens: number;
  latest_sync_run: EmailSyncRun | null;
  triage: EmailTriageState;
}
