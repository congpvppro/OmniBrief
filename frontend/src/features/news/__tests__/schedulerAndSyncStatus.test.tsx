import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

const SAMPLE_ARTICLE = {
  id: "11111111-1111-1111-1111-111111111111",
  source_id: "22222222-2222-2222-2222-222222222222",
  source_type: "rss",
  source_name: "OpenAI News",
  canonical_url: "https://openai.com/news/scheduled-update",
  title: "Scheduled Sync Intelligence Update",
  summary: "Hệ thống tự động cập nhật tin tức AI theo chu kỳ 3 giờ.",
  long_summary: "- Đồng bộ định kỳ an toàn.\n- Không trùng lặp khi bấm Sync Now.",
  tags: ["scheduler", "llm"],
  importance_score: 9,
  signal_heat_count: 1,
  related_sources: [],
  published_at: "2026-12-03T10:00:00Z",
  fetched_at: "2026-12-03T11:00:00Z",
};

describe("Ticket 07: Live Sync Polling, Overlap Notice & Relative Last Synced", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("displays relative Last synced timestamp for completed sync runs", async () => {
    const fiveMinutesAgo = new Date(Date.now() - 5 * 60 * 1000).toISOString();

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({
          run: {
            id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            trigger_type: "scheduled",
            status: "completed",
            fetched_count: 5,
            deduplicated_count: 2,
            curated_count: 1,
            dropped_count: 2,
            failed_count: 0,
            error_summary: null,
            started_at: fiveMinutesAgo,
            finished_at: fiveMinutesAgo,
          },
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [{ date: "2026-12-03", count: 1 }],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 1,
          limit: 50,
          offset: 0,
          articles: [SAMPLE_ARTICLE],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    expect(await screen.findByText(/Synced · 1 curated · 2 deduped/i)).toBeInTheDocument();
    expect(screen.getByText(/Last synced 5m ago/i)).toBeInTheDocument();
  });

  it("polls live status when a sync is running and automatically refreshes Daily Brief on completion", async () => {
    let runCompleted = false;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        const nowIso = new Date().toISOString();
        return jsonResponse({
          run: {
            id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            trigger_type: "scheduled",
            status: runCompleted ? "completed" : "running",
            fetched_count: runCompleted ? 3 : 0,
            deduplicated_count: runCompleted ? 1 : 0,
            curated_count: runCompleted ? 1 : 0,
            dropped_count: runCompleted ? 1 : 0,
            failed_count: 0,
            error_summary: null,
            started_at: nowIso,
            finished_at: runCompleted ? nowIso : null,
          },
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: runCompleted ? [{ date: "2026-12-03", count: 1 }] : [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: runCompleted ? 1 : 0,
          limit: 50,
          offset: 0,
          articles: runCompleted ? [SAMPLE_ARTICLE] : [],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    expect(await screen.findByRole("button", { name: /syncing/i })).toBeDisabled();
    expect(screen.getByText(/Syncing enabled sources/i)).toBeInTheDocument();

    runCompleted = true;

    await waitFor(
      () => {
        expect(screen.getByText("Scheduled Sync Intelligence Update")).toBeInTheDocument();
      },
      { timeout: 5000 },
    );
    expect(screen.getByRole("button", { name: /sync now/i })).toBeEnabled();
    expect(screen.getByText(/Last synced just now/i)).toBeInTheDocument();
  });

  it("handles Sync Now overlap cleanly with status notice and live polling until completion", async () => {
    let activeRunning = false;
    let completed = false;
    const nowIso = new Date().toISOString();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/news/sync") && init?.method === "POST") {
        activeRunning = true;
        return jsonResponse({
          already_running: true,
          run: {
            id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
            trigger_type: "scheduled",
            status: "running",
            fetched_count: 0,
            deduplicated_count: 0,
            curated_count: 0,
            dropped_count: 0,
            failed_count: 0,
            error_summary: null,
            started_at: nowIso,
            finished_at: null,
          },
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        if (!activeRunning && !completed) {
          return jsonResponse({ run: null });
        }
        return jsonResponse({
          run: {
            id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
            trigger_type: "scheduled",
            status: completed ? "completed" : "running",
            fetched_count: completed ? 2 : 0,
            deduplicated_count: 0,
            curated_count: completed ? 1 : 0,
            dropped_count: completed ? 1 : 0,
            failed_count: 0,
            error_summary: null,
            started_at: nowIso,
            finished_at: completed ? new Date().toISOString() : null,
          },
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: completed ? [{ date: "2026-12-03", count: 1 }] : [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: completed ? 1 : 0,
          limit: 50,
          offset: 0,
          articles: completed ? [SAMPLE_ARTICLE] : [],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const syncButton = await screen.findByRole("button", { name: /sync now/i });
    await user.click(syncButton);

    expect(await screen.findByRole("status")).toHaveTextContent(
      /sync is already in progress/i,
    );
    expect(screen.getByRole("button", { name: /syncing/i })).toBeDisabled();

    await act(async () => {
      completed = true;
      activeRunning = false;
    });

    await waitFor(
      () => {
        expect(screen.getByText("Scheduled Sync Intelligence Update")).toBeInTheDocument();
      },
      { timeout: 5000 },
    );
    expect(screen.queryByText(/sync is already in progress/i)).not.toBeInTheDocument();
    expect(screen.getByText(/Last synced just now/i)).toBeInTheDocument();
  });

  it("triggers background Sync Now, shows live chunk progress and cooldown, and refreshes Daily Brief progressively", async () => {
    let phase: "idle" | "cooldown" | "completed" = "idle";
    const nowIso = new Date().toISOString();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/news/sync") && init?.method === "POST") {
        expect(JSON.parse(String(init.body))).toEqual({ background: true });
        phase = "cooldown";
        return jsonResponse({
          already_running: false,
          run: {
            id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
            trigger_type: "manual",
            status: "running",
            fetched_count: 10,
            deduplicated_count: 0,
            curated_count: 0,
            dropped_count: 0,
            failed_count: 0,
            error_summary: null,
            started_at: nowIso,
            finished_at: null,
            queued_count: 4,
            processed_count: 0,
            progress_stage: "curating",
          },
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        if (phase === "idle") {
          return jsonResponse({ run: null });
        }
        if (phase === "cooldown") {
          return jsonResponse({
            run: {
              id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
              trigger_type: "manual",
              status: "running",
              fetched_count: 10,
              deduplicated_count: 0,
              curated_count: 1,
              dropped_count: 0,
              failed_count: 0,
              error_summary: null,
              started_at: nowIso,
              finished_at: null,
              queued_count: 4,
              processed_count: 2,
              progress_stage: "cooldown",
            },
          });
        }
        return jsonResponse({
          run: {
            id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
            trigger_type: "manual",
            status: "completed",
            fetched_count: 10,
            deduplicated_count: 1,
            curated_count: 2,
            dropped_count: 7,
            failed_count: 0,
            error_summary: null,
            started_at: nowIso,
            finished_at: new Date().toISOString(),
            queued_count: 4,
            processed_count: 4,
            progress_stage: null,
          },
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: phase === "idle" ? [] : [{ date: "2026-12-03", count: 1 }],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: phase === "idle" ? 0 : 1,
          limit: 50,
          offset: 0,
          articles: phase === "idle" ? [] : [SAMPLE_ARTICLE],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const syncButton = await screen.findByRole("button", { name: /sync now/i });
    await user.click(syncButton);

    await waitFor(
      () => {
        expect(
          screen.getByText(
            /Syncing enabled sources · 2\/4 processed \(1 saved\) · waiting for rate limit\.\.\./i,
          ),
        ).toBeInTheDocument();
      },
      { timeout: 5000 },
    );
    expect(screen.getByText("Scheduled Sync Intelligence Update")).toBeInTheDocument();

    await act(async () => {
      phase = "completed";
    });

    await waitFor(
      () => {
        expect(screen.getByText(/Synced · 2 curated · 1 deduped/i)).toBeInTheDocument();
      },
      { timeout: 5000 },
    );
    expect(screen.getByRole("button", { name: /sync now/i })).toBeEnabled();
  });
});
