import { apiRequest } from "../../shared/api/client";
import type { EmailConnection, EmailConnectionStatus, OAuthStartResponse } from "./types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isConnectionStatus(value: unknown): value is EmailConnectionStatus {
  return value === "connected" || value === "needs_reauth" || value === "disconnected";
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
  };
}

function parseOAuthStartResponse(raw: unknown): OAuthStartResponse {
  if (!isRecord(raw) || typeof raw.authorize_url !== "string" || !raw.authorize_url) {
    throw new Error("Invalid OAuthStartResponse contract returned by API.");
  }
  return { authorize_url: raw.authorize_url };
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
