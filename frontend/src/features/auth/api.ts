import { apiRequest } from "../../shared/api/client";
import type { LoginCredentials, OwnerSession } from "../../shared/api/types";

function parseOwnerSession(payload: unknown): OwnerSession {
  if (typeof payload !== "object" || payload === null) {
    throw new Error("Invalid session payload from server.");
  }
  const record = payload as Record<string, unknown>;
  if (
    typeof record.user_id !== "string" ||
    typeof record.email !== "string" ||
    (record.auth_mode !== "cookie" && record.auth_mode !== "dev_auto_login")
  ) {
    throw new Error("Invalid OwnerSession contract returned by API.");
  }
  return {
    user_id: record.user_id,
    email: record.email,
    auth_mode: record.auth_mode,
  };
}

function parseLogoutResponse(payload: unknown): { status: "logged_out" } {
  if (typeof payload === "object" && payload !== null) {
    const status = (payload as Record<string, unknown>).status;
    if (status === "logged_out") {
      return { status: "logged_out" };
    }
  }
  throw new Error("Unexpected logout response.");
}

export async function fetchCurrentOwner(signal?: AbortSignal): Promise<OwnerSession> {
  return apiRequest("/api/v1/auth/me", { method: "GET", signal }, parseOwnerSession);
}

export async function loginOwner(credentials: LoginCredentials): Promise<OwnerSession> {
  return apiRequest(
    "/api/v1/auth/login",
    {
      method: "POST",
      body: JSON.stringify(credentials),
    },
    parseOwnerSession,
  );
}

export async function logoutOwner(): Promise<{ status: "logged_out" }> {
  return apiRequest("/api/v1/auth/logout", { method: "POST" }, parseLogoutResponse);
}
