import { apiRequest } from "../../shared/api/client";
import type {
  EmailConnection,
  EmailConnectionStatus,
  EmailDetail,
  EmailFeedbackKind,
  EmailItem,
  EmailListResponse,
  EmailStats,
  EmailSyncMode,
  EmailSyncPhase,
  EmailSyncRun,
  EmailSyncRunEnvelope,
  EmailSyncStatus,
  EmailSyncTriggerType,
  EmailTopic,
  EmailTray,
  EmailTriageState,
  LatestEmailSyncRunEnvelope,
  MarkTrayHandledResponse,
  OAuthStartResponse,
} from "./types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isConnectionStatus(value: unknown): value is EmailConnectionStatus {
  return value === "connected" || value === "needs_reauth" || value === "disconnected";
}

function isSyncTriggerType(value: unknown): value is EmailSyncTriggerType {
  return (
    value === "manual_initial" ||
    value === "manual_new" ||
    value === "manual_older" ||
    value === "scheduled"
  );
}

function isSyncStatus(value: unknown): value is EmailSyncStatus {
  return value === "running" || value === "completed" || value === "failed";
}

function isSyncPhase(value: unknown): value is EmailSyncPhase {
  return value === "listing" || value === "fetching" || value === "done";
}

function isEmailTray(value: unknown): value is EmailTray {
  return (
    value === "needs_reply" ||
    value === "updates" ||
    value === "promotional" ||
    value === "sales" ||
    value === "spam"
  );
}

function isEmailTopic(value: unknown): value is EmailTopic {
  return (
    value === "career" ||
    value === "school" ||
    value === "finance" ||
    value === "general"
  );
}

function parseOptionalEmailTray(value: unknown, fieldName: string): EmailTray | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (!isEmailTray(value)) {
    throw new Error(`Invalid ${fieldName} contract returned by API.`);
  }
  return value;
}

function parseOptionalEmailTopic(value: unknown): EmailTopic | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (!isEmailTopic(value)) {
    throw new Error("Invalid topic contract returned by API.");
  }
  return value;
}

function parseEmailConnection(raw: unknown): EmailConnection {
  if (!isRecord(raw) || !isConnectionStatus(raw.status)) {
    throw new Error("Invalid EmailConnection contract returned by API.");
  }
  const scopes = Array.isArray(raw.scopes)
    ? raw.scopes.filter((item): item is string => typeof item === "string")
    : [];
  return {
    status: raw.status,
    gmail_address: typeof raw.gmail_address === "string" ? raw.gmail_address : null,
    scopes,
    last_synced_at: typeof raw.last_synced_at === "string" ? raw.last_synced_at : null,
    last_error: typeof raw.last_error === "string" ? raw.last_error : null,
    oauth_configured: Boolean(raw.oauth_configured),
    can_write: typeof raw.can_write === "boolean" ? raw.can_write : undefined,
    can_compose: typeof raw.can_compose === "boolean" ? raw.can_compose : undefined,
    can_modify: typeof raw.can_modify === "boolean" ? raw.can_modify : undefined,
    write_scope_notice: typeof raw.write_scope_notice === "string" ? raw.write_scope_notice : null,
  };
}

function parseOAuthStartResponse(raw: unknown): OAuthStartResponse {
  if (!isRecord(raw) || typeof raw.authorize_url !== "string" || !raw.authorize_url) {
    throw new Error("Invalid OAuthStartResponse contract returned by API.");
  }
  return { authorize_url: raw.authorize_url };
}

function parseEmailSyncRun(raw: unknown): EmailSyncRun {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    !isSyncTriggerType(raw.trigger_type) ||
    !isSyncStatus(raw.status) ||
    !isSyncPhase(raw.phase) ||
    typeof raw.fetched_count !== "number" ||
    typeof raw.total_count !== "number" ||
    typeof raw.started_at !== "string"
  ) {
    throw new Error("Invalid EmailSyncRun contract returned by API.");
  }
  return {
    id: raw.id,
    trigger_type: raw.trigger_type,
    status: raw.status,
    phase: raw.phase,
    fetched_count: raw.fetched_count,
    total_count: raw.total_count,
    started_at: raw.started_at,
    finished_at: typeof raw.finished_at === "string" ? raw.finished_at : null,
    error_summary: typeof raw.error_summary === "string" ? raw.error_summary : null,
  };
}

function parseEmailSyncRunEnvelope(raw: unknown): EmailSyncRunEnvelope {
  if (!isRecord(raw)) {
    throw new Error("Invalid EmailSyncRunEnvelope contract returned by API.");
  }
  return {
    run: parseEmailSyncRun(raw.run),
    already_running: Boolean(raw.already_running),
  };
}

function parseLatestEmailSyncRunEnvelope(raw: unknown): LatestEmailSyncRunEnvelope {
  if (!isRecord(raw)) {
    throw new Error("Invalid LatestEmailSyncRunEnvelope contract returned by API.");
  }
  return {
    run: raw.run === null || raw.run === undefined ? null : parseEmailSyncRun(raw.run),
  };
}

function parseTrayProbs(raw: unknown): Record<string, number> | null {
  if (!isRecord(raw)) {
    return null;
  }
  const result: Record<string, number> = {};
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value === "number" && Number.isFinite(value)) {
      result[key] = value;
    }
  }
  return Object.keys(result).length > 0 ? result : null;
}

function parseEmailItem(raw: unknown): EmailItem {
  if (
    !isRecord(raw) ||
    typeof raw.id !== "string" ||
    typeof raw.gmail_message_id !== "string" ||
    typeof raw.thread_id !== "string" ||
    typeof raw.from_email !== "string" ||
    typeof raw.received_at !== "string"
  ) {
    throw new Error("Invalid EmailItem contract returned by API.");
  }
  return {
    id: raw.id,
    gmail_message_id: raw.gmail_message_id,
    thread_id: raw.thread_id,
    from_name: typeof raw.from_name === "string" ? raw.from_name : "",
    from_email: raw.from_email,
    from_domain: typeof raw.from_domain === "string" ? raw.from_domain : "",
    subject: typeof raw.subject === "string" ? raw.subject : "",
    snippet: typeof raw.snippet === "string" ? raw.snippet : "",
    received_at: raw.received_at,
    has_unsubscribe: Boolean(raw.has_unsubscribe),
    is_reply_to_me: Boolean(raw.is_reply_to_me),
    gmail_is_unread: Boolean(raw.gmail_is_unread),
    is_read: Boolean(raw.is_read),
    tray: parseOptionalEmailTray(raw.tray, "tray"),
    effective_tray: parseOptionalEmailTray(
      raw.effective_tray !== undefined ? raw.effective_tray : raw.tray,
      "effective_tray",
    ),
    predicted_tray: parseOptionalEmailTray(raw.predicted_tray, "predicted_tray"),
    corrected_tray: parseOptionalEmailTray(raw.corrected_tray, "corrected_tray"),
    topic: parseOptionalEmailTopic(raw.topic),
    urgency: typeof raw.urgency === "number" ? raw.urgency : null,
    is_handled: Boolean(raw.is_handled),
    is_personal: typeof raw.is_personal === "number" ? raw.is_personal : null,
    low_confidence: Boolean(raw.low_confidence),
    is_calibrated: typeof raw.is_calibrated === "boolean" ? raw.is_calibrated : null,
    tray_probs: parseTrayProbs(raw.tray_probs),
  };
}

function parseEmailTriageState(raw: unknown): EmailTriageState {
  if (
    !isRecord(raw) ||
    typeof raw.active !== "boolean" ||
    typeof raw.rate_limited !== "boolean" ||
    typeof raw.run_classified !== "number" ||
    typeof raw.run_failed !== "number" ||
    typeof raw.run_total !== "number" ||
    typeof raw.run_input_tokens !== "number" ||
    typeof raw.updated_at !== "string"
  ) {
    throw new Error("Invalid EmailTriageState contract returned by API.");
  }
  return {
    active: raw.active,
    rate_limited: raw.rate_limited,
    next_retry_at: typeof raw.next_retry_at === "string" ? raw.next_retry_at : null,
    last_tick_at: typeof raw.last_tick_at === "string" ? raw.last_tick_at : null,
    run_started_at: typeof raw.run_started_at === "string" ? raw.run_started_at : null,
    run_finished_at: typeof raw.run_finished_at === "string" ? raw.run_finished_at : null,
    run_classified: raw.run_classified,
    run_failed: raw.run_failed,
    run_total: raw.run_total,
    run_input_tokens: raw.run_input_tokens,
    last_error: typeof raw.last_error === "string" ? raw.last_error : null,
    updated_at: raw.updated_at,
  };
}

function parseEmailStats(raw: unknown): EmailStats {
  if (
    !isRecord(raw) ||
    typeof raw.needs_reply !== "number" ||
    typeof raw.updates !== "number" ||
    typeof raw.promotional !== "number" ||
    typeof raw.sales !== "number" ||
    typeof raw.spam !== "number" ||
    typeof raw.pending !== "number" ||
    typeof raw.done !== "number" ||
    typeof raw.classified !== "number" ||
    typeof raw.corrected !== "number" ||
    typeof raw.estimated_usd !== "number" ||
    typeof raw.total_input_tokens !== "number"
  ) {
    throw new Error("Invalid EmailStats contract returned by API.");
  }
  return {
    needs_reply: raw.needs_reply,
    updates: raw.updates,
    promotional: raw.promotional,
    sales: raw.sales,
    spam: raw.spam,
    pending: raw.pending,
    done: raw.done,
    classified: raw.classified,
    corrected: raw.corrected,
    agreement: typeof raw.agreement === "number" ? raw.agreement : null,
    estimated_usd: raw.estimated_usd,
    total_input_tokens: raw.total_input_tokens,
    latest_sync_run:
      raw.latest_sync_run === null || raw.latest_sync_run === undefined
        ? null
        : parseEmailSyncRun(raw.latest_sync_run),
    triage: parseEmailTriageState(raw.triage),
  };
}

function parseEmailListResponse(raw: unknown): EmailListResponse {
  if (
    !isRecord(raw) ||
    !Array.isArray(raw.emails) ||
    typeof raw.total !== "number" ||
    typeof raw.limit !== "number" ||
    typeof raw.offset !== "number"
  ) {
    throw new Error("Invalid EmailListResponse contract returned by API.");
  }
  return {
    emails: raw.emails.map(parseEmailItem),
    total: raw.total,
    limit: raw.limit,
    offset: raw.offset,
  };
}

function parseEmailDetail(raw: unknown): EmailDetail {
  const base = parseEmailItem(raw);
  if (!isRecord(raw) || typeof raw.body_clean !== "string") {
    throw new Error("Invalid EmailDetail contract returned by API.");
  }
  return {
    ...base,
    body_clean: raw.body_clean,
    synced_at: typeof raw.synced_at === "string" ? raw.synced_at : null,
  };
}

export async function fetchEmailConnection(signal?: AbortSignal): Promise<EmailConnection> {
  return apiRequest(
    "/api/v1/email/connection",
    { method: "GET", signal },
    parseEmailConnection,
  );
}

export async function startGmailOAuth(): Promise<OAuthStartResponse> {
  return apiRequest(
    "/api/v1/email/oauth/start",
    { method: "POST" },
    parseOAuthStartResponse,
  );
}

export async function upgradeGmailOAuth(): Promise<OAuthStartResponse> {
  return apiRequest(
    "/api/v1/email/oauth/upgrade",
    { method: "POST" },
    parseOAuthStartResponse,
  );
}

export async function disconnectGmail(purgeData: boolean): Promise<EmailConnection> {
  return apiRequest(
    "/api/v1/email/disconnect",
    {
      method: "POST",
      body: JSON.stringify({ purge_data: purgeData }),
    },
    parseEmailConnection,
  );
}

export async function triggerEmailSync(
  mode: EmailSyncMode,
  background = false,
): Promise<EmailSyncRunEnvelope> {
  return apiRequest(
    "/api/v1/email/sync",
    {
      method: "POST",
      body: JSON.stringify({ mode, background }),
    },
    parseEmailSyncRunEnvelope,
  );
}

export async function fetchLatestEmailSync(
  signal?: AbortSignal,
): Promise<LatestEmailSyncRunEnvelope> {
  return apiRequest(
    "/api/v1/email/sync/latest",
    { method: "GET", signal },
    parseLatestEmailSyncRunEnvelope,
  );
}

function parseMarkTrayHandledResponse(raw: unknown): MarkTrayHandledResponse {
  if (
    !isRecord(raw) ||
    !isEmailTray(raw.tray) ||
    typeof raw.count !== "number" ||
    !Array.isArray(raw.email_ids)
  ) {
    throw new Error("Invalid MarkTrayHandledResponse contract returned by API.");
  }
  return {
    tray: raw.tray,
    count: raw.count,
    email_ids: raw.email_ids.filter((id): id is string => typeof id === "string"),
  };
}

export async function fetchEmails(
  params: {
    tray?: string;
    topic?: string | null;
    includeHandled?: boolean;
    handledOnly?: boolean;
    query?: string;
    limit?: number;
    offset?: number;
  },
  signal?: AbortSignal,
): Promise<EmailListResponse> {
  const search = new URLSearchParams();
  if (params.tray && params.tray !== "all") {
    search.set("tray", params.tray);
  }
  if (params.topic) {
    search.set("topic", params.topic);
  }
  if (params.handledOnly) {
    search.set("handled_only", "true");
  } else if (params.includeHandled) {
    search.set("include_handled", "true");
  }
  if (params.query && params.query.trim()) {
    search.set("q", params.query.trim());
  }
  search.set("limit", String(params.limit ?? 50));
  search.set("offset", String(params.offset ?? 0));
  return apiRequest(
    `/api/v1/email/emails?${search.toString()}`,
    { method: "GET", signal },
    parseEmailListResponse,
  );
}

export async function markEmailRead(emailId: string, isRead = true): Promise<EmailItem> {
  return apiRequest(
    `/api/v1/email/emails/${encodeURIComponent(emailId)}/read`,
    {
      method: "POST",
      body: JSON.stringify({ is_read: isRead }),
    },
    parseEmailItem,
  );
}

export async function submitEmailFeedback(
  emailId: string,
  kind: EmailFeedbackKind,
  value: string | null,
): Promise<EmailItem> {
  return apiRequest(
    `/api/v1/email/emails/${encodeURIComponent(emailId)}/feedback`,
    {
      method: "POST",
      body: JSON.stringify({ kind, value }),
    },
    parseEmailItem,
  );
}

export async function markTrayAllHandled(tray: EmailTray): Promise<MarkTrayHandledResponse> {
  return apiRequest(
    `/api/v1/email/trays/${encodeURIComponent(tray)}/mark-all-handled`,
    { method: "POST" },
    parseMarkTrayHandledResponse,
  );
}

export async function fetchEmailDetail(
  emailId: string,
  signal?: AbortSignal,
): Promise<EmailDetail> {
  return apiRequest(
    `/api/v1/email/emails/${encodeURIComponent(emailId)}`,
    { method: "GET", signal },
    parseEmailDetail,
  );
}

export async function fetchEmailStats(signal?: AbortSignal): Promise<EmailStats> {
  return apiRequest(
    "/api/v1/email/stats",
    { method: "GET", signal },
    parseEmailStats,
  );
}

export async function startEmailTriage(): Promise<EmailTriageState> {
  return apiRequest(
    "/api/v1/email/triage/start",
    { method: "POST" },
    parseEmailTriageState,
  );
}
