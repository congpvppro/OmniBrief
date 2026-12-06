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
