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

describe("Phase 2 Email Sync Triggers, List & Plain-Text Reader Pane", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=emails");
    vi.restoreAllMocks();
  });

  it("supports Fetch emails (initial), Sync new, Fetch more, already_running notice, and plain-text Reader Pane", async () => {
    const syncModes: string[] = [];
    const emailRows = [
      {
        id: "11111111-1111-1111-1111-111111111111",
        gmail_message_id: "gm-1",
        thread_id: "th-1",
        from_name: "Recruiter",
        from_email: "recruiter@company.com",
        from_domain: "company.com",
        subject: "Interview Invitation",
        snippet: "Can we meet Thursday at 2pm?",
        received_at: "2026-12-06T12:00:00Z",
        has_unsubscribe: false,
        is_reply_to_me: true,
        gmail_is_unread: true,
        is_read: false,
        tray: null,
        topic: null,
        urgency: null,
        is_handled: false,
      },
      {
        id: "22222222-2222-2222-2222-222222222222",
        gmail_message_id: "gm-2",
        thread_id: "th-2",
        from_name: "Newsletter",
        from_email: "digest@promo.io",
        from_domain: "promo.io",
        subject: "HTML Only Digest",
        snippet: "Safe plain text summary without scripts or pixels.",
        received_at: "2026-12-06T09:00:00Z",
        has_unsubscribe: true,
        is_reply_to_me: false,
        gmail_is_unread: false,
        is_read: false,
        tray: null,
        topic: null,
        urgency: null,
        is_handled: false,
      },
    ];
    let currentEmails: typeof emailRows = [];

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
          status: "connected",
          gmail_address: "owner.inbox@gmail.com",
          scopes: ["https://www.googleapis.com/auth/gmail.readonly"],
          last_synced_at: currentEmails.length > 0 ? "2026-12-06T12:05:00Z" : null,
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
        return jsonResponse({
          emails: currentEmails,
          total: currentEmails.length,
          limit: 50,
          offset: 0,
        });
      }
      if (url.endsWith("/api/v1/email/sync")) {
        const payload = JSON.parse(String(init?.body ?? "{}"));
        syncModes.push(payload.mode);
        if (payload.mode === "initial") {
          currentEmails = [...emailRows];
          return jsonResponse({
            already_running: false,
            run: {
              id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
              trigger_type: "manual_initial",
              status: "completed",
              phase: "done",
              fetched_count: 2,
              total_count: 2,
              started_at: "2026-12-06T12:04:00Z",
              finished_at: "2026-12-06T12:05:00Z",
              error_summary: null,
            },
          });
        }
        if (payload.mode === "new") {
          return jsonResponse({
            already_running: true,
            run: {
              id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
              trigger_type: "manual_new",
              status: "running",
              phase: "fetching",
              fetched_count: 1,
              total_count: 3,
              started_at: "2026-12-06T12:06:00Z",
              finished_at: null,
              error_summary: null,
            },
          });
        }
        return jsonResponse({
          already_running: false,
          run: {
            id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
            trigger_type: "manual_older",
            status: "completed",
            phase: "done",
            fetched_count: 1,
            total_count: 1,
            started_at: "2026-12-06T12:07:00Z",
            finished_at: "2026-12-06T12:07:05Z",
            error_summary: null,
          },
        });
      }
      if (url.endsWith(`/api/v1/email/emails/${emailRows[1].id}/read`)) {
        return jsonResponse({ ...emailRows[1], is_read: true });
      }
      if (url.endsWith(`/api/v1/email/emails/${emailRows[1].id}`)) {
        return jsonResponse({
          ...emailRows[1],
          body_clean: "Safe plain text summary.\nLiteral text: <img src='https://x.invalid/px.gif'>",
          synced_at: "2026-12-06T12:05:00Z",
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    // 1. Initial empty connected state shows Fetch emails.
    const fetchBtn = await screen.findByRole("button", { name: /fetch emails/i });
    await user.click(fetchBtn);

    expect(await screen.findByText("Interview Invitation")).toBeInTheDocument();
    expect(screen.getByText("HTML Only Digest")).toBeInTheDocument();
    expect(syncModes).toEqual(["initial"]);

    // 2. Click second email row -> fetches detail and renders plain text without HTML <img> tags.
    await user.click(screen.getByText("HTML Only Digest"));
    const readerBody = await screen.findByTestId("email-reader-body");
    expect(readerBody).toHaveTextContent("Safe plain text summary.");
    expect(readerBody.querySelector("img")).toBeNull();
    expect(readerBody.querySelector("script")).toBeNull();

    const gmailLink = screen.getByRole("link", { name: /open in gmail/i });
    expect(gmailLink).toHaveAttribute(
      "href",
      `https://mail.google.com/mail/u/0/#inbox/${emailRows[1].thread_id}`,
    );

    // 3. Sync new (returning already_running=true) displays running notice, then Fetch more works once complete.
    await user.click(screen.getByRole("button", { name: /sync new/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/already in progress/i);
    const fetchMoreBtn = screen.getByRole("button", { name: /fetch more/i });
    expect(fetchMoreBtn).toBeDisabled();

    await waitFor(
      () => {
        expect(fetchMoreBtn).toBeEnabled();
      },
      { timeout: 3000 },
    );

    await user.click(fetchMoreBtn);
    await waitFor(() => {
      expect(syncModes).toEqual(["initial", "new", "older"]);
    });
  });
});
