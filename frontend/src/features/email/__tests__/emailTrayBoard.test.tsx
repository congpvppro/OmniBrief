import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

interface MockEmailRecord {
  id: string;
  gmail_message_id: string;
  thread_id: string;
  from_name: string;
  from_email: string;
  from_domain: string;
  subject: string;
  snippet: string;
  body_clean: string;
  received_at: string;
  has_unsubscribe: boolean;
  is_reply_to_me: boolean;
  gmail_is_unread: boolean;
  is_read: boolean;
  tray: string | null;
  effective_tray: string | null;
  predicted_tray: string | null;
  corrected_tray: string | null;
  topic: string | null;
  urgency: number | null;
  is_handled: boolean;
  is_personal: number | null;
  low_confidence: boolean;
  is_calibrated: boolean | null;
  tray_probs: Record<string, number> | null;
}

describe("Phase 2 Email Tray Board, Topic Filters, Corrections, Handled & Keyboard Triage", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=emails");
    vi.restoreAllMocks();
  });

  it("supports 5 Tray tabs + Done, Topic chips, is_read, Move to Tray, Mark all done + Undo, and keyboard shortcuts", async () => {
    const initialEmails: MockEmailRecord[] = [
      {
        id: "11111111-1111-1111-1111-111111111111",
        gmail_message_id: "gm-1",
        thread_id: "th-1",
        from_name: "Talent Team",
        from_email: "talent@acme.ai",
        from_domain: "acme.ai",
        subject: "Staff Engineer Interview",
        snippet: "Are you free Thursday at 2pm?",
        body_clean: "Hi Owner,\n\nAre you free Thursday at 2pm for the final loop?",
        received_at: "2026-12-06T12:00:00Z",
        has_unsubscribe: false,
        is_reply_to_me: true,
        gmail_is_unread: true,
        is_read: false,
        tray: "needs_reply",
        effective_tray: "needs_reply",
        predicted_tray: "needs_reply",
        corrected_tray: null,
        topic: "career",
        urgency: 5,
        is_handled: false,
        is_personal: 0.92,
        low_confidence: false,
        is_calibrated: true,
        tray_probs: {
          needs_reply: 0.84,
          updates: 0.11,
          promotional: 0.03,
          sales: 0.01,
          spam: 0.01,
        },
      },
      {
        id: "22222222-2222-2222-2222-222222222222",
        gmail_message_id: "gm-2",
        thread_id: "th-2",
        from_name: "Advisor",
        from_email: "advisor@university.edu",
        from_domain: "university.edu",
        subject: "Thesis Checkpoint Deadline",
        snippet: "Upload checkpoint slides before 5pm.",
        body_clean: "Please upload your thesis checkpoint slides before 5pm UTC.",
        received_at: "2026-12-06T11:30:00Z",
        has_unsubscribe: false,
        is_reply_to_me: false,
        gmail_is_unread: false,
        is_read: false,
        tray: "needs_reply",
        effective_tray: "needs_reply",
        predicted_tray: "needs_reply",
        corrected_tray: null,
        topic: "school",
        urgency: 4,
        is_handled: false,
        is_personal: 0.55,
        low_confidence: true,
        is_calibrated: true,
        tray_probs: {
          needs_reply: 0.52,
          updates: 0.42,
          promotional: 0.03,
          sales: 0.02,
          spam: 0.01,
        },
      },
      {
        id: "33333333-3333-3333-3333-333333333333",
        gmail_message_id: "gm-3",
        thread_id: "th-3",
        from_name: "Bank Alerts",
        from_email: "alerts@bank.example",
        from_domain: "bank.example",
        subject: "Monthly Statement Ready",
        snippet: "Your November statement is available.",
        body_clean: "Your November bank statement is ready.",
        received_at: "2026-12-06T10:00:00Z",
        has_unsubscribe: false,
        is_reply_to_me: false,
        gmail_is_unread: false,
        is_read: true,
        tray: "updates",
        effective_tray: "updates",
        predicted_tray: "updates",
        corrected_tray: null,
        topic: "finance",
        urgency: 2,
        is_handled: false,
        is_personal: 0.1,
        low_confidence: false,
        is_calibrated: true,
        tray_probs: {
          needs_reply: 0.06,
          updates: 0.88,
          promotional: 0.03,
          sales: 0.02,
          spam: 0.01,
        },
      },
      {
        id: "44444444-4444-4444-4444-444444444444",
        gmail_message_id: "gm-4",
        thread_id: "th-4",
        from_name: "AI Weekly",
        from_email: "digest@news.io",
        from_domain: "news.io",
        subject: "Weekly AI Digest",
        snippet: "Top papers of the week.",
        body_clean: "Weekly AI Digest plain text.",
        received_at: "2026-12-06T09:00:00Z",
        has_unsubscribe: true,
        is_reply_to_me: false,
        gmail_is_unread: false,
        is_read: true,
        tray: "promotional",
        effective_tray: "promotional",
        predicted_tray: "promotional",
        corrected_tray: null,
        topic: "general",
        urgency: 1,
        is_handled: false,
        is_personal: 0.04,
        low_confidence: false,
        is_calibrated: true,
        tray_probs: {
          needs_reply: 0.03,
          updates: 0.12,
          promotional: 0.81,
          sales: 0.03,
          spam: 0.01,
        },
      },
    ];

    const emailsState = initialEmails.map((e) => ({ ...e }));
    const readCalls: Array<{ id: string; is_read: boolean }> = [];
    const feedbackCalls: Array<{ id: string; kind: string; value: string | null }> = [];
    const markAllCalls: string[] = [];

    const buildStats = () => {
      const counts: Record<string, number> = {
        needs_reply: 0,
        updates: 0,
        promotional: 0,
        sales: 0,
        spam: 0,
      };
      let done = 0;
      let corrected = 0;
      for (const item of emailsState) {
        if (item.corrected_tray && item.corrected_tray !== item.predicted_tray) {
          corrected += 1;
        }
        if (item.is_handled) {
          done += 1;
        } else if (item.tray && item.tray in counts) {
          counts[item.tray] += 1;
        }
      }
      const classified = emailsState.length;
      return {
        needs_reply: counts.needs_reply,
        updates: counts.updates,
        promotional: counts.promotional,
        sales: counts.sales,
        spam: counts.spam,
        pending: 0,
        done,
        classified,
        corrected,
        agreement: (classified - corrected) / classified,
        estimated_usd: 0.0001,
        total_input_tokens: 900,
        latest_sync_run: null,
        triage: {
          active: false,
          rate_limited: false,
          next_retry_at: null,
          last_tick_at: null,
          run_started_at: null,
          run_finished_at: null,
          run_classified: 4,
          run_failed: 0,
          run_total: 4,
          run_input_tokens: 900,
          last_error: null,
          updated_at: "2026-12-06T12:00:00Z",
        },
      };
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const urlStr = typeof input === "string" ? input : input.toString();
      const parsed = new URL(urlStr, "http://localhost");
      const path = parsed.pathname;

      if (path === "/api/v1/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (path === "/api/v1/email/connection") {
        return jsonResponse({
          status: "connected",
          gmail_address: "owner.inbox@gmail.com",
          scopes: ["https://www.googleapis.com/auth/gmail.readonly"],
          last_synced_at: "2026-12-06T12:05:00Z",
          last_error: null,
          oauth_configured: true,
        });
      }
      if (path === "/api/v1/email/sync/latest") {
        return jsonResponse({ run: null });
      }
      if (path === "/api/v1/email/stats") {
        return jsonResponse(buildStats());
      }
      if (path === "/api/v1/email/emails") {
        const tray = parsed.searchParams.get("tray");
        const topic = parsed.searchParams.get("topic");
        const handledOnly = parsed.searchParams.get("handled_only") === "true";
        const q = (parsed.searchParams.get("q") ?? parsed.searchParams.get("query") ?? "")
          .trim()
          .toLowerCase();

        const filtered = emailsState.filter((item) => {
          if (handledOnly ? !item.is_handled : item.is_handled) return false;
          if (tray && tray !== "all" && item.tray !== tray) return false;
          if (topic && item.topic !== topic) return false;
          if (
            q &&
            !item.subject.toLowerCase().includes(q) &&
            !item.snippet.toLowerCase().includes(q) &&
            !item.from_name.toLowerCase().includes(q)
          ) {
            return false;
          }
          return true;
        });

        if (tray === "needs_reply") {
          filtered.sort((a, b) => (b.urgency ?? 0) - (a.urgency ?? 0));
        }

        return jsonResponse({
          emails: filtered,
          total: filtered.length,
          limit: 50,
          offset: 0,
        });
      }

      const detailMatch = path.match(/^\/api\/v1\/email\/emails\/([^/]+)$/);
      if (detailMatch) {
        const found = emailsState.find((e) => e.id === detailMatch[1]);
        if (!found) return jsonResponse({ detail: "Not found" }, 404);
        return jsonResponse({ ...found, synced_at: "2026-12-06T12:05:00Z" });
      }

      const readMatch = path.match(/^\/api\/v1\/email\/emails\/([^/]+)\/read$/);
      if (readMatch && init?.method === "POST") {
        const payload = JSON.parse(String(init.body ?? "{}"));
        const found = emailsState.find((e) => e.id === readMatch[1]);
        if (!found) return jsonResponse({ detail: "Not found" }, 404);
        found.is_read = Boolean(payload.is_read ?? true);
        readCalls.push({ id: found.id, is_read: found.is_read });
        return jsonResponse(found);
      }

      const fbMatch = path.match(/^\/api\/v1\/email\/emails\/([^/]+)\/feedback$/);
      if (fbMatch && init?.method === "POST") {
        const payload = JSON.parse(String(init.body ?? "{}"));
        const found = emailsState.find((e) => e.id === fbMatch[1]);
        if (!found) return jsonResponse({ detail: "Not found" }, 404);
        feedbackCalls.push({ id: found.id, kind: payload.kind, value: payload.value ?? null });
        if (payload.kind === "corrected_tray") {
          found.tray = payload.value;
          found.effective_tray = payload.value;
          found.corrected_tray = payload.value;
        } else if (payload.kind === "handled") {
          found.is_handled = true;
        } else if (payload.kind === "unhandled") {
          found.is_handled = false;
        }
        return jsonResponse(found);
      }

      const batchMatch = path.match(/^\/api\/v1\/email\/trays\/([^/]+)\/mark-all-handled$/);
      if (batchMatch && init?.method === "POST") {
        const tray = batchMatch[1];
        markAllCalls.push(tray);
        const ids: string[] = [];
        for (const item of emailsState) {
          if (!item.is_handled && item.tray === tray) {
            item.is_handled = true;
            ids.push(item.id);
          }
        }
        return jsonResponse({ tray, count: ids.length, email_ids: ids });
      }

      throw new Error(`Unexpected fetch: ${urlStr}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    // 1. Renders 5 Tray tabs + All + Done with counts, plus Topic chips.
    const trayNav = await screen.findByRole("tablist", { name: /email trays/i });
    expect(within(trayNav).getByRole("tab", { name: /needs reply/i })).toHaveTextContent("2");
    expect(within(trayNav).getByRole("tab", { name: /updates/i })).toHaveTextContent("1");
    expect(within(trayNav).getByRole("tab", { name: /promotional/i })).toHaveTextContent("1");
    expect(within(trayNav).getByRole("tab", { name: /sales/i })).toHaveTextContent("0");
    expect(within(trayNav).getByRole("tab", { name: /spam/i })).toHaveTextContent("0");
    expect(within(trayNav).getByRole("tab", { name: /done/i })).toHaveTextContent("0");

    const topicGroup = screen.getByRole("group", { name: /topic filters/i });
    for (const label of ["All", "Career", "School", "Finance", "General"]) {
      expect(within(topicGroup).getByRole("button", { name: label })).toBeInTheDocument();
    }

    // 2. Unread dot driven by is_read=false -> clicking row triggers POST /read and clears unread dot.
    expect(screen.getAllByLabelText("Unread")).toHaveLength(2);
    expect(screen.getAllByLabelText("Urgent")).toHaveLength(2);

    await user.click(screen.getByText("Thesis Checkpoint Deadline"));
    await waitFor(() => {
      expect(readCalls).toContainEqual({
        id: "22222222-2222-2222-2222-222222222222",
        is_read: true,
      });
    });

    // Reader pane shows top-2 tray_probs chips, low_confidence badge, Human badge, Move to Tray, Done.
    const reader = screen.getByRole("complementary", { name: /email reader/i });
    expect(within(reader).getByText(/needs_reply 52%/i)).toBeInTheDocument();
    expect(within(reader).getByText(/updates 42%/i)).toBeInTheDocument();
    expect(within(reader).getByText(/low confidence/i)).toBeInTheDocument();
    expect(within(reader).getByText("Human")).toBeInTheDocument();

    // 3. Move to Tray selector updates tray & agreement %.
    const moveSelect = within(reader).getByLabelText(/move to tray/i);
    await user.selectOptions(moveSelect, "updates");
    await waitFor(() => {
      expect(feedbackCalls).toContainEqual({
        id: "22222222-2222-2222-2222-222222222222",
        kind: "corrected_tray",
        value: "updates",
      });
    });
    await waitFor(() => {
      expect(screen.getByTestId("email-triage-footer")).toHaveTextContent("Agreement: 75%");
    });

    // 4. Filter by Updates tray -> Mark all done -> Undo toast restores.
    await user.click(within(trayNav).getByRole("tab", { name: /updates/i }));
    const markAllBtn = await screen.findByRole("button", { name: /mark all done/i });
    await user.click(markAllBtn);

    await waitFor(() => {
      expect(markAllCalls).toEqual(["updates"]);
    });
    const toast = await screen.findByTestId("email-undo-toast");
    expect(toast).toHaveTextContent(/marked 2 emails/i);
    await user.click(within(toast).getByRole("button", { name: /undo/i }));

    await waitFor(() => {
      expect(screen.getByText("Monthly Statement Ready")).toBeInTheDocument();
    });

    // 5. Topic filter chip filters within active tray.
    await user.click(within(topicGroup).getByRole("button", { name: "School" }));
    await waitFor(() => {
      expect(screen.queryByText("Monthly Statement Ready")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Thesis Checkpoint Deadline")).toBeInTheDocument();

    // 6. Keyboard shortcuts 'j' + 'e' select and mark email Done (and do not fire inside search input).
    const searchInput = screen.getByLabelText(/search emails/i);
    await user.click(searchInput);
    await user.type(searchInput, "j");
    await user.type(searchInput, "e");
    expect(feedbackCalls.filter((c) => c.kind === "handled")).toHaveLength(0);
    await user.clear(searchInput);
    searchInput.blur();

    await screen.findByText("Thesis Checkpoint Deadline");
    await user.keyboard("j");
    await user.keyboard("e");
    await waitFor(() => {
      expect(feedbackCalls).toContainEqual({
        id: "22222222-2222-2222-2222-222222222222",
        kind: "handled",
        value: null,
      });
    });

    // 7. Done tab shows handled email and Undo button in Reader Pane.
    await user.click(within(topicGroup).getByRole("button", { name: "All" }));
    await user.click(within(trayNav).getByRole("tab", { name: /done/i }));
    expect(await screen.findByText("Thesis Checkpoint Deadline")).toBeInTheDocument();
  });
});
