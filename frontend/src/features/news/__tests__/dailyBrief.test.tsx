import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

function problemResponse(status: number, code: string, detail: string): Response {
  return jsonResponse(
    {
      type: `https://omnibrief.local/problems/${code.toLowerCase()}`,
      title: code,
      status,
      detail,
      code,
      trace_id: "test-trace-id",
    },
    status,
    "application/problem+json",
  );
}

const SAMPLE_ARTICLES = [
  {
    id: "11111111-1111-1111-1111-111111111111",
    source_id: "22222222-2222-2222-2222-222222222222",
    source_type: "rss",
    source_name: "OpenAI News",
    canonical_url: "https://openai.com/news/reasoning-update",
    title: "Adaptive Compute Reasoning Update",
    summary: "OpenAI ra mắt cải tiến suy luận giúp tối ưu hiệu năng lập trình.",
    long_summary: "- Tăng độ chính xác benchmark.\n- Giảm độ trễ suy luận.",
    tags: ["reasoning", "llm"],
    importance_score: 9,
    signal_heat_count: 1,
    published_at: "2026-12-03T10:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
  {
    id: "33333333-3333-3333-3333-333333333333",
    source_id: "22222222-2222-2222-2222-222222222222",
    source_type: "rss",
    source_name: "Simon Willison's Weblog",
    canonical_url: "https://simonwillison.net/2026/dec/3/tool-evals",
    title: "Deterministic Evals for Tool Calling",
    summary: "Tổng hợp kinh nghiệm xây dựng bộ kiểm thử ổn định cho tool-calling agent.",
    long_summary: null,
    tags: ["evals", "agents"],
    importance_score: 6,
    signal_heat_count: 1,
    published_at: "2026-12-03T08:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
];

describe("Daily Brief Sync Now & Article Rendering", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("triggers Sync Now, displays ranked Articles with Vietnamese summaries, and opens Reader preview", async () => {
    let synced = false;
    const syncGate: { release: (() => void) | null } = { release: null };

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
        expect(init.credentials).toBe("include");
        await new Promise<void>((resolve) => {
          syncGate.release = resolve;
        });
        synced = true;
        return jsonResponse({
          run: {
            id: "44444444-4444-4444-4444-444444444444",
            trigger_type: "manual",
            status: "completed",
            fetched_count: 4,
            deduplicated_count: 1,
            curated_count: 2,
            dropped_count: 1,
            failed_count: 0,
            error_summary: null,
            started_at: "2026-12-03T11:00:00Z",
            finished_at: "2026-12-03T11:00:05Z",
          },
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({
          run: synced
            ? {
                id: "44444444-4444-4444-4444-444444444444",
                trigger_type: "manual",
                status: "completed",
                fetched_count: 4,
                deduplicated_count: 1,
                curated_count: 2,
                dropped_count: 1,
                failed_count: 0,
                error_summary: null,
                started_at: "2026-12-03T11:00:00Z",
                finished_at: "2026-12-03T11:00:05Z",
              }
            : null,
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: synced ? [{ date: "2026-12-03", count: 2 }] : [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: synced ? 2 : 0,
          limit: 50,
          offset: 0,
          articles: synced ? SAMPLE_ARTICLES : [],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const syncButton = await screen.findByRole("button", { name: /sync now/i });
    await user.click(syncButton);

    expect(screen.getByRole("button", { name: /syncing/i })).toBeDisabled();
    syncGate.release?.();

    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();
    expect(
      screen.getByText("OpenAI ra mắt cải tiến suy luận giúp tối ưu hiệu năng lập trình."),
    ).toBeInTheDocument();
    expect(screen.getByText("9/10")).toBeInTheDocument();
    expect(screen.getByText(/2 articles/i)).toBeInTheDocument();
    expect(screen.getByText(/2 curated/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /adaptive compute reasoning update/i }));
    const reader = screen.getByLabelText("Article Reader");
    expect(within(reader).getByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();
    expect(within(reader).getByText(/Tăng độ chính xác benchmark/i)).toBeInTheDocument();
    const originalLink = within(reader).getByRole("link", { name: /read original source/i });
    expect(originalLink).toHaveAttribute("href", "https://openai.com/news/reasoning-update");
    expect(originalLink).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("displays RFC 9457 error alert when Sync Now fails due to missing LLM key", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 0,
          limit: 50,
          offset: 0,
          articles: [],
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/news/sync") && init?.method === "POST") {
        return problemResponse(
          503,
          "LLM_NOT_CONFIGURED",
          "LLM_API_KEY must be configured before curating news articles.",
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: /sync now/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "LLM_API_KEY must be configured before curating news articles.",
    );
  });

  it("shows actionable DB error and Retry button that recovers Daily Brief on click", async () => {
    let briefCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: briefCalls > 0 ? [{ date: "2026-12-03", count: 1 }] : [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        briefCalls += 1;
        if (briefCalls === 1) {
          return problemResponse(
            503,
            "DATABASE_UNAVAILABLE",
            "Database is currently unavailable. Check PostgreSQL connectivity and APP_DATABASE_URL.",
          );
        }
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 1,
          limit: 50,
          offset: 0,
          articles: [SAMPLE_ARTICLES[0]],
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({ run: null });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Database is currently unavailable.",
    );
    await user.click(screen.getByRole("button", { name: /retry/i }));

    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
