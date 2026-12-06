import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

describe("Phase 2 Emails Connection Lifecycle & Workspace Tab", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=emails");
    vi.restoreAllMocks();
  });

  it("opens Emails tab from ?tab=emails and renders Connect Gmail prompt when disconnected", async () => {
    const assignMock = vi.fn();
    Object.defineProperty(window, "location", {
      writable: true,
      value: { ...window.location, assign: assignMock, search: "?tab=emails" },
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/email/connection")) {
        return jsonResponse({
          status: "disconnected",
          gmail_address: null,
          scopes: [],
          last_synced_at: null,
          last_error: null,
          oauth_configured: true,
        });
      }
      if (url.endsWith("/api/v1/email/oauth/start")) {
        expect(init?.method).toBe("POST");
        return jsonResponse({
          authorize_url: "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByRole("heading", { name: /^emails$/i })).toBeInTheDocument();
    expect(await screen.findByText(/connect your gmail inbox/i)).toBeInTheDocument();

    const connectBtn = screen.getByRole("button", { name: /connect gmail/i });
    await user.click(connectBtn);

    await waitFor(() => {
      expect(assignMock).toHaveBeenCalledWith(
        "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
      );
    });
  });

  it("renders needs_reauth warning banner with one-click Reconnect Gmail", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/email/connection")) {
        return jsonResponse({
          status: "needs_reauth",
          gmail_address: "owner.inbox@gmail.com",
          scopes: ["https://www.googleapis.com/auth/gmail.readonly"],
          last_synced_at: "2026-12-06T12:00:00Z",
          last_error: "Gmail authorization expired or was revoked. Reconnect Gmail.",
          oauth_configured: true,
        });
      }
      if (url.endsWith("/api/v1/email/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/email/stats")) {
        return jsonResponse({
          needs_reply: 0,
          updates: 0,
          promotional: 0,
          sales: 0,
          spam: 0,
          pending: 0,
          done: 0,
          classified: 0,
          corrected: 0,
          agreement: null,
          estimated_usd: 0,
          total_input_tokens: 0,
          latest_sync_run: null,
          triage: {
            active: false,
            rate_limited: false,
            next_retry_at: null,
            last_tick_at: null,
            run_started_at: null,
            run_finished_at: null,
            run_classified: 0,
            run_failed: 0,
            run_total: 0,
            run_input_tokens: 0,
            last_error: null,
            updated_at: "2026-12-06T12:00:00Z",
          },
        });
      }
      if (url.includes("/api/v1/email/emails?")) {
        return jsonResponse({ emails: [], total: 0, limit: 50, offset: 0 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    expect(await screen.findByRole("alert")).toHaveTextContent(/authorization expired/i);
    expect(screen.getByRole("button", { name: /reconnect gmail/i })).toBeInTheDocument();
  });

  it("supports Disconnect confirmation modal keeping local data by default and opt-in purge", async () => {
    let status: "connected" | "disconnected" = "connected";
    const disconnectPayloads: unknown[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/email/connection")) {
        return jsonResponse({
          status,
          gmail_address: status === "connected" ? "owner.inbox@gmail.com" : null,
          scopes: status === "connected" ? ["https://www.googleapis.com/auth/gmail.readonly"] : [],
          last_synced_at: null,
          last_error: null,
          oauth_configured: true,
        });
      }
      if (url.endsWith("/api/v1/email/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/email/stats")) {
        return jsonResponse({
          needs_reply: 0,
          updates: 0,
          promotional: 0,
          sales: 0,
          spam: 0,
          pending: 0,
          done: 0,
          classified: 0,
          corrected: 0,
          agreement: null,
          estimated_usd: 0,
          total_input_tokens: 0,
          latest_sync_run: null,
          triage: {
            active: false,
            rate_limited: false,
            next_retry_at: null,
            last_tick_at: null,
            run_started_at: null,
            run_finished_at: null,
            run_classified: 0,
            run_failed: 0,
            run_total: 0,
            run_input_tokens: 0,
            last_error: null,
            updated_at: "2026-12-06T12:00:00Z",
          },
        });
      }
      if (url.includes("/api/v1/email/emails?")) {
        return jsonResponse({ emails: [], total: 0, limit: 50, offset: 0 });
      }
      if (url.endsWith("/api/v1/email/disconnect")) {
        const parsed = JSON.parse(String(init?.body ?? "{}"));
        disconnectPayloads.push(parsed);
        status = "disconnected";
        return jsonResponse({
          status: "disconnected",
          gmail_address: parsed.purge_data ? null : "owner.inbox@gmail.com",
          scopes: [],
          last_synced_at: null,
          last_error: null,
          oauth_configured: true,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    await screen.findByText("owner.inbox@gmail.com");
    await user.click(screen.getByRole("button", { name: /disconnect gmail/i }));

    const dialog = await screen.findByRole("dialog");
    const purgeCheckbox = screen.getByRole("checkbox", {
      name: /purge.*local emails/i,
    });
    expect(purgeCheckbox).not.toBeChecked();

    await user.click(purgeCheckbox);
    expect(purgeCheckbox).toBeChecked();

    await user.click(
      screen.getByRole("button", { name: /^confirm disconnect$/i }),
    );

    await waitFor(() => {
      expect(dialog).not.toBeInTheDocument();
    });
    expect(disconnectPayloads).toEqual([{ purge_data: true }]);
    expect(await screen.findByText(/connect your gmail inbox/i)).toBeInTheDocument();
  });
});
