export type EmailConnectionStatus = "connected" | "needs_reauth" | "disconnected";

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
