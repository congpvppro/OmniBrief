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

describe("Phase 2 Email Triage Drainer, Rate-Limit Banner & Stats Footer", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=emails");
    vi.restoreAllMocks();
  });

  it("shows Start sorting when pending > 0, live Triage progress bar, 429 cooldown next_retry_at, and footer metrics", async () => {
    let phase: "pending" | "rate_limited" | "completed" = "pending";
    let startCalls = 0;

    const pendingEmail = {
      id: "11111111-1111-1111-1111-111111111111",
      gmail_message_id: "gm-1",
      thread_id: "th-1",
      from_name: "Talent Team",
      from_email: "talent@acme.ai",
      from_domain: "acme.ai",
      subject: "Final Interview Scheduling",
      snippet: "Please pick a slot for Thursday.",
      received_at: "2026-12-06T12:00:00Z",
      has_unsubscribe: false,
      is_reply_to_me: true,
      gmail_is_unread: true,
      is_read: false,
      tray: null as string | null,
      topic: null as string | null,
      urgency: null as number | null,
      is_handled: false,
      is_personal: null as number | null,
      low_confidence: false,
      is_calibrated: null as boolean | null,
      tray_probs: null as Record<string, number> | null,
    };

    const classifiedEmail = {
      ...pendingEmail,
      tray: "needs_reply",
      topic: "career",
      urgency: 5,
      is_personal: 0.92,
      low_confidence: false,
      is_calibrated: true,
      tray_probs: {
        needs_reply: 0.85,
        updates: 0.1,
        promotional: 0.02,
        sales: 0.02,
        spam: 0.01,
      },
    };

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
          status: "connected",
          gmail_address: "owner.inbox@gmail.com",
          scopes: ["https://www.googleapis.com/auth/gmail.readonly"],
          last_synced_at: "2026-12-06T12:05:00Z",
          last_error: null,
          oauth_configured: true,
        });
      }
      if (url.endsWith("/api/v1/email/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/email/emails?")) {
        return jsonResponse({
          emails: [phase === "completed" ? classifiedEmail : pendingEmail],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      if (url.endsWith("/api/v1/email/triage/start")) {
        startCalls += 1;
        if (startCalls === 1) {
          phase = "rate_limited";
          return jsonResponse({
            active: true,
            rate_limited: false,
            next_retry_at: null,
            last_tick_at: "2026-12-06T12:06:00Z",
            run_started_at: "2026-12-06T12:06:00Z",
            run_finished_at: null,
            run_classified: 0,
            run_failed: 0,
            run_total: 2,
            run_input_tokens: 0,
            last_error: null,
            updated_at: "2026-12-06T12:06:00Z",
          });
        }
        phase = "completed";
        return jsonResponse({
          active: false,
          rate_limited: false,
          next_retry_at: null,
          last_tick_at: "2026-12-06T12:07:00Z",
          run_started_at: "2026-12-06T12:06:00Z",
          run_finished_at: "2026-12-06T12:07:00Z",
          run_classified: 2,
          run_failed: 0,
          run_total: 2,
          run_input_tokens: 600,
          last_error: null,
          updated_at: "2026-12-06T12:07:00Z",
        });
      }
      if (url.endsWith("/api/v1/email/stats")) {
        if (phase === "pending") {
          return jsonResponse({
            needs_reply: 0,
            updates: 0,
            promotional: 0,
            sales: 0,
            spam: 0,
            pending: 2,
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
              updated_at: "2026-12-06T12:05:00Z",
            },
          });
        }
        if (phase === "rate_limited") {
          return jsonResponse({
            needs_reply: 1,
            updates: 0,
            promotional: 0,
            sales: 0,
            spam: 0,
            pending: 1,
            done: 0,
            classified: 1,
            corrected: 0,
            agreement: 1.0,
            estimated_usd: 0.000013,
            total_input_tokens: 300,
            latest_sync_run: null,
            triage: {
              active: true,
              rate_limited: true,
              next_retry_at: "2026-12-06T12:11:10Z",
              last_tick_at: "2026-12-06T12:06:05Z",
              run_started_at: "2026-12-06T12:06:00Z",
              run_finished_at: null,
              run_classified: 1,
              run_failed: 0,
              run_total: 2,
              run_input_tokens: 300,
              last_error: "TypeSafe Jev classifier rate-limited request (HTTP 429).",
              updated_at: "2026-12-06T12:06:05Z",
            },
          });
        }
        return jsonResponse({
          needs_reply: 2,
          updates: 0,
          promotional: 0,
          sales: 0,
          spam: 0,
          pending: 0,
          done: 0,
          classified: 2,
          corrected: 0,
          agreement: 1.0,
          estimated_usd: 0.000025,
          total_input_tokens: 600,
          latest_sync_run: null,
          triage: {
            active: false,
            rate_limited: false,
            next_retry_at: null,
            last_tick_at: "2026-12-06T12:07:00Z",
            run_started_at: "2026-12-06T12:06:00Z",
            run_finished_at: "2026-12-06T12:07:00Z",
            run_classified: 2,
            run_failed: 0,
            run_total: 2,
            run_input_tokens: 600,
            last_error: null,
            updated_at: "2026-12-06T12:07:00Z",
          },
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    // 1. Start sorting button is visible when pending > 0.
    const startBtn = await screen.findByRole("button", { name: /start sorting/i });
    await user.click(startBtn);

    // 2. Active triage / 429 rate-limit banner with next_retry_at appears.
    await waitFor(
      () => {
        expect(screen.getByText(/rate limit/i)).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
    expect(screen.getByText(/12:11:10/)).toBeInTheDocument();

    // 3. Resume now completes triage -> classified badges & footer metrics render.
    const resumeBtn = screen.getByRole("button", { name: /resume now/i });
    await user.click(resumeBtn);

    expect(await screen.findByText("needs_reply")).toBeInTheDocument();
    expect(screen.getByText("career")).toBeInTheDocument();
    expect(screen.getByTestId("email-triage-footer")).toHaveTextContent(/Classified:\s*2/i);
    expect(screen.getByTestId("email-triage-footer")).toHaveTextContent(/Agreement:\s*100%/i);
    expect(screen.getByTestId("email-triage-footer")).toHaveTextContent(/\$0\.0000/);
  });
});
