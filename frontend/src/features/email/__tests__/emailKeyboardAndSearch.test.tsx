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

function makeSeedEmails(): MockEmailRecord[] {
  return [
    {
      id: "11111111-1111-1111-1111-111111111111",
      gmail_message_id: "gm-1",
      thread_id: "th-keyboard-1",
      from_name: "Talent Team",
      from_email: "talent@acme.ai",
      from_domain: "acme.ai",
      subject: "Staff Engineer Interview Loop",
      snippet: "Are you available Thursday?",
      body_clean: "Plain text body for Staff Engineer Interview Loop.",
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
      tray_probs: { needs_reply: 0.85, updates: 0.1 },
    },
    {
      id: "22222222-2222-2222-2222-222222222222",
      gmail_message_id: "gm-2",
      thread_id: "th-keyboard-2",
      from_name: "Advisor",
      from_email: "advisor@university.edu",
      from_domain: "university.edu",
      subject: "Thesis Checkpoint Deadline",
      snippet: "Upload slides before 5pm.",
      body_clean: "Plain text body for Thesis Checkpoint Deadline.",
      received_at: "2026-12-06T11:00:00Z",
      has_unsubscribe: false,
      is_reply_to_me: false,
      gmail_is_unread: true,
      is_read: false,
      tray: "needs_reply",
      effective_tray: "needs_reply",
      predicted_tray: "needs_reply",
      corrected_tray: null,
      topic: "school",
      urgency: 4,
      is_handled: false,
      is_personal: 0.85,
      low_confidence: true,
      is_calibrated: true,
      tray_probs: { needs_reply: 0.52, updates: 0.42 },
    },
    {
      id: "33333333-3333-3333-3333-333333333333",
      gmail_message_id: "gm-3",
      thread_id: "th-keyboard-3",
      from_name: "Bank Alerts",
      from_email: "alerts@bank.example",
      from_domain: "bank.example",
      subject: "Monthly Statement Ready",
      snippet: "Your November statement is ready.",
      body_clean: "Plain text body for Monthly Statement Ready.",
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
      tray_probs: { updates: 0.9, needs_reply: 0.05 },
    },
  ];
}

function setupMockApi(emailsState: MockEmailRecord[]) {
  const readCalls: string[] = [];
  const feedbackCalls: Array<{ id: string; kind: string; value: string | null }> = [];
  const listQueries: Array<{ tray: string | null; topic: string | null; q: string }> = [];

  const buildStats = () => {
    const counts: Record<string, number> = {
      needs_reply: 0,
      updates: 0,
      promotional: 0,
      sales: 0,
      spam: 0,
    };
    let done = 0;
    for (const item of emailsState) {
      if (item.is_handled) {
        done += 1;
      } else if (item.tray && item.tray in counts) {
        counts[item.tray] += 1;
      }
    }
    return {
      ...counts,
      pending: 0,
      done,
      classified: emailsState.length,
      corrected: 0,
      agreement: 1.0,
      estimated_usd: 0.0001,
      total_input_tokens: 750,
      latest_sync_run: null,
      triage: {
        active: false,
        rate_limited: false,
        next_retry_at: null,
        last_tick_at: null,
        run_started_at: null,
        run_finished_at: null,
        run_classified: emailsState.length,
        run_failed: 0,
        run_total: emailsState.length,
        run_input_tokens: 750,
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
      const q = (parsed.searchParams.get("q") ?? "").trim();
      listQueries.push({ tray, topic, q });

      const qLower = q.toLowerCase();
      const filtered = emailsState.filter((item) => {
        if (handledOnly ? !item.is_handled : item.is_handled) return false;
        if (tray && tray !== "all" && item.tray !== tray) return false;
        if (topic && item.topic !== topic) return false;
        if (
          qLower &&
          !item.subject.toLowerCase().includes(qLower) &&
          !item.snippet.toLowerCase().includes(qLower) &&
          !item.from_name.toLowerCase().includes(qLower)
        ) {
          return false;
        }
        return true;
      });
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
      const found = emailsState.find((e) => e.id === readMatch[1]);
      if (!found) return jsonResponse({ detail: "Not found" }, 404);
      found.is_read = true;
      readCalls.push(found.id);
      return jsonResponse(found);
    }

    const fbMatch = path.match(/^\/api\/v1\/email\/emails\/([^/]+)\/feedback$/);
    if (fbMatch && init?.method === "POST") {
      const payload = JSON.parse(String(init.body ?? "{}"));
      const found = emailsState.find((e) => e.id === fbMatch[1]);
      if (!found) return jsonResponse({ detail: "Not found" }, 404);
      feedbackCalls.push({ id: found.id, kind: payload.kind, value: payload.value ?? null });
      if (payload.kind === "handled") {
        found.is_handled = true;
      } else if (payload.kind === "unhandled") {
        found.is_handled = false;
      } else if (payload.kind === "corrected_tray") {
        found.tray = payload.value;
        found.effective_tray = payload.value;
        found.corrected_tray = payload.value;
      }
      return jsonResponse(found);
    }

    throw new Error(`Unexpected fetch: ${urlStr}`);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { readCalls, feedbackCalls, listQueries };
}

describe("Phase 2 Ticket 05: Keyboard Triage Shortcuts & Focus Guards", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=emails");
    vi.restoreAllMocks();
  });

  it("supports j/ArrowDown, k/ArrowUp navigation with read marking, o to open in Gmail, e to toggle Done/Undo, Escape to close Reader, and shortcut hints", async () => {
    const emailsState = makeSeedEmails();
    const { readCalls, feedbackCalls } = setupMockApi(emailsState);
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    render(<App />);
    const user = userEvent.setup();

    await screen.findByText("Staff Engineer Interview Loop");

    // Discoverable keyboard shortcut hints render in Emails UI footer.
    const hints = screen.getByTestId("email-keyboard-hints");
    expect(hints).toHaveTextContent(/j\/k|↑\/↓/i);
    expect(hints).toHaveTextContent(/done/i);
    expect(hints).toHaveTextContent(/gmail/i);
    expect(hints).toHaveTextContent(/esc/i);

    expect(screen.queryByRole("complementary", { name: /email reader/i })).not.toBeInTheDocument();

    // ArrowDown from body (no row focused yet) selects first email, opens Reader, and marks read.
    await user.keyboard("{ArrowDown}");
    const reader = await screen.findByRole("complementary", { name: /email reader/i });
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    });
    expect(readCalls).toContain(emailsState[0].id);

    // j moves to second email and marks read.
    await user.keyboard("j");
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Thesis Checkpoint Deadline.")).toBeInTheDocument();
    });
    expect(readCalls).toContain(emailsState[1].id);

    // ArrowDown moves to third email.
    await user.keyboard("{ArrowDown}");
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Monthly Statement Ready.")).toBeInTheDocument();
    });

    // k moves back to second email, ArrowUp moves back to first email.
    await user.keyboard("k");
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Thesis Checkpoint Deadline.")).toBeInTheDocument();
    });
    await user.keyboard("{ArrowUp}");
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    });

    // o opens selected email thread in Gmail in a safe new tab.
    await user.keyboard("o");
    expect(openSpy).toHaveBeenCalledWith(
      "https://mail.google.com/mail/u/0/#inbox/th-keyboard-1",
      "_blank",
      "noopener,noreferrer",
    );

    // Escape closes Reader Pane completely.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("complementary", { name: /email reader/i })).not.toBeInTheDocument();
    });

    // Select first email with j (re-opening Reader) and press e to mark Done.
    await user.keyboard("j");
    const reopenedReader = await screen.findByRole("complementary", { name: /email reader/i });
    await waitFor(() => {
      expect(within(reopenedReader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    });
    await user.keyboard("e");
    await waitFor(() => {
      expect(feedbackCalls).toContainEqual({
        id: emailsState[0].id,
        kind: "handled",
        value: null,
      });
    });

    // Switch to Done tab, select handled email with j, and press e to Undo.
    const trayNav = screen.getByRole("tablist", { name: /email trays/i });
    await user.click(within(trayNav).getByRole("tab", { name: /done/i }));
    await screen.findByText("Staff Engineer Interview Loop");
    await user.keyboard("j");
    const doneReader = await screen.findByRole("complementary", { name: /email reader/i });
    await waitFor(() => {
      expect(within(doneReader).getByRole("button", { name: /^undo$/i })).toBeInTheDocument();
    });
    await user.keyboard("e");
    await waitFor(() => {
      expect(feedbackCalls).toContainEqual({
        id: emailsState[0].id,
        kind: "unhandled",
        value: null,
      });
    });
  });

  it("strictly guards shortcuts when focus is inside input, select, textarea, contenteditable, or open modal/menu", async () => {
    const emailsState = makeSeedEmails();
    const { feedbackCalls } = setupMockApi(emailsState);
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);

    render(<App />);
    const user = userEvent.setup();

    await screen.findByText("Staff Engineer Interview Loop");

    // Select email 1 first so `e` and `o` would fire if unguarded.
    await user.keyboard("j");
    const reader = await screen.findByRole("complementary", { name: /email reader/i });
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    });

    // 1. Focus inside search <input>: j/k/ArrowDown/ArrowUp/e/o must NOT fire.
    const searchInput = screen.getByLabelText(/search emails/i);
    await user.click(searchInput);
    await user.keyboard("jeok{ArrowDown}{ArrowUp}");
    expect(openSpy).not.toHaveBeenCalled();
    expect(feedbackCalls).toHaveLength(0);
    expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    await user.clear(searchInput);
    searchInput.blur();

    // 2. Focus inside Move to Tray <select>: ArrowDown/ArrowUp/j/k/e/o must NOT trigger email shortcuts.
    const moveSelect = within(reader).getByLabelText(/move to tray/i);
    moveSelect.focus();
    await user.keyboard("jeok{ArrowDown}{ArrowUp}");
    expect(openSpy).not.toHaveBeenCalled();
    expect(feedbackCalls).toHaveLength(0);
    moveSelect.blur();

    // 3. Focus inside a <textarea>, [contenteditable="true"], and [role="menu"]: shortcuts must NOT fire.
    const textarea = document.createElement("textarea");
    const editableDiv = document.createElement("div");
    editableDiv.setAttribute("contenteditable", "true");
    editableDiv.tabIndex = 0;
    const menuEl = document.createElement("div");
    menuEl.setAttribute("role", "menu");
    const menuItem = document.createElement("button");
    menuItem.setAttribute("role", "menuitem");
    menuEl.appendChild(menuItem);
    document.body.append(textarea, editableDiv, menuEl);

    try {
      textarea.focus();
      await user.keyboard("jeok{ArrowDown}");
      editableDiv.focus();
      await user.keyboard("jeok{ArrowDown}");
      menuItem.focus();
      await user.keyboard("jeok{ArrowDown}");

      expect(openSpy).not.toHaveBeenCalled();
      expect(feedbackCalls).toHaveLength(0);
    } finally {
      textarea.remove();
      editableDiv.remove();
      menuEl.remove();
    }

    // 4. Open Disconnect modal ([role="dialog"]): j/k/e/o/ArrowDown must NOT fire.
    await user.click(screen.getByRole("button", { name: /disconnect gmail/i }));
    await screen.findByRole("dialog");
    await user.keyboard("jeok{ArrowDown}");
    expect(openSpy).not.toHaveBeenCalled();
    expect(feedbackCalls).toHaveLength(0);

    // Escape closes Disconnect modal without closing Reader Pane.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
  });

  it("filters within active Tray and Topic, handles Escape in search input without closing Reader, and resets empty filters via Reset filters", async () => {
    const emailsState = makeSeedEmails();
    const { listQueries } = setupMockApi(emailsState);

    render(<App />);
    const user = userEvent.setup();

    await screen.findByText("Staff Engineer Interview Loop");

    // Open first email in Reader Pane so we can verify Escape inside search doesn't close Reader.
    await user.keyboard("j");
    const reader = screen.getByRole("complementary", { name: /email reader/i });
    await waitFor(() => {
      expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();
    });

    // Switch to Needs Reply tray + School topic + search within active tray.
    const trayNav = screen.getByRole("tablist", { name: /email trays/i });
    await user.click(within(trayNav).getByRole("tab", { name: /needs reply/i }));
    const topicGroup = screen.getByRole("group", { name: /topic filters/i });
    await user.click(within(topicGroup).getByRole("button", { name: "School" }));

    const searchInput = screen.getByLabelText(/search emails/i);
    await user.click(searchInput);
    await user.type(searchInput, "Checkpoint");

    await waitFor(() => {
      expect(listQueries).toContainEqual({
        tray: "needs_reply",
        topic: "school",
        q: "Checkpoint",
      });
    });
    const main = screen.getByRole("main");
    expect(within(main).getByText("Thesis Checkpoint Deadline")).toBeInTheDocument();
    expect(within(main).queryByText("Staff Engineer Interview Loop")).not.toBeInTheDocument();

    // Escape inside search input clears query & blurs input, leaving Reader Pane intact.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(searchInput).toHaveValue("");
      expect(searchInput).not.toHaveFocus();
    });
    expect(within(reader).getByText("Plain text body for Staff Engineer Interview Loop.")).toBeInTheDocument();

    // Search for an item outside active tray/topic -> shows "No matching emails" + "Reset filters".
    await user.click(searchInput);
    await user.type(searchInput, "Monthly Statement");
    await user.keyboard("{Enter}");

    expect(await screen.findByRole("heading", { name: "No matching emails" })).toBeInTheDocument();
    const resetBtn = screen.getByRole("button", { name: "Reset filters" });
    await user.click(resetBtn);

    await waitFor(() => {
      expect(within(main).getByText("Staff Engineer Interview Loop")).toBeInTheDocument();
      expect(within(main).getByText("Thesis Checkpoint Deadline")).toBeInTheDocument();
      expect(within(main).getByText("Monthly Statement Ready")).toBeInTheDocument();
    });
    expect(searchInput).toHaveValue("");
  });
});
