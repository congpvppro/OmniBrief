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

interface MockCredential {
  provider: "x" | "reddit";
  status: "connected" | "reauth_required" | "not_configured";
  status_detail: string | null;
  cookie_count: number;
  last_verified_at: string | null;
  updated_at: string | null;
}

function installPhase15Mocks() {
  let credentials: MockCredential[] = [
    {
      provider: "x",
      status: "reauth_required",
      status_detail: "X session expired; please update cookies.",
      cookie_count: 2,
      last_verified_at: null,
      updated_at: "2026-12-05T10:00:00Z",
    },
    {
      provider: "reddit",
      status: "not_configured",
      status_detail: null,
      cookie_count: 0,
      last_verified_at: null,
      updated_at: null,
    },
  ];
  const createdPayloads: Array<Record<string, unknown>> = [];

  const articles = [
    {
      id: "aaaa0001-0000-0000-0000-000000000001",
      source_id: "src-yt",
      source_type: "youtube",
      source_name: "Andrej Karpathy",
      canonical_url: "https://www.youtube.com/watch?v=yt1",
      title: "Tokenization Deep Dive",
      summary: "Giải thích chi tiết thuật toán BPE và tokenizer hiện đại.",
      long_summary: "- Phân tích cách BPE xử lý đa ngôn ngữ.",
      tags: ["youtube", "tokenizer"],
      importance_score: 9,
      signal_heat_count: 1,
      related_sources: [],
      metadata: { has_transcript: true, views: 125400, channel_name: "Andrej Karpathy" },
      published_at: "2026-12-05T09:00:00Z",
      fetched_at: "2026-12-05T09:05:00Z",
    },
    {
      id: "aaaa0002-0000-0000-0000-000000000002",
      source_id: "src-rd",
      source_type: "reddit",
      source_name: "r/MachineLearning",
      canonical_url: "https://www.reddit.com/r/MachineLearning/comments/123",
      title: "Ring Attention Scaling Notes",
      summary: "Thảo luận cộng đồng về tối ưu bộ nhớ ngữ cảnh dài.",
      long_summary: null,
      tags: ["reddit", "attention"],
      importance_score: 8,
      signal_heat_count: 1,
      related_sources: [],
      metadata: { subreddit: "MachineLearning", score: 310, comments: 42 },
      published_at: "2026-12-05T08:00:00Z",
      fetched_at: "2026-12-05T08:05:00Z",
    },
    {
      id: "aaaa0003-0000-0000-0000-000000000003",
      source_id: "src-x",
      source_type: "x_kol",
      source_name: "Andrej Karpathy (X)",
      canonical_url: "https://x.com/karpathy/status/9001",
      title: "@karpathy: Minimalist LLM training recipes",
      summary: "Chia sẻ kinh nghiệm huấn luyện LLM gọn nhẹ và ổn định.",
      long_summary: null,
      tags: ["x", "training"],
      importance_score: 9,
      signal_heat_count: 1,
      related_sources: [],
      metadata: { handle: "karpathy", likes: 4200, reposts: 610 },
      published_at: "2026-12-05T07:00:00Z",
      fetched_at: "2026-12-05T07:05:00Z",
    },
  ];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/v1/auth/me")) {
      return jsonResponse({
        user_id: "00000000-0000-0000-0000-000000000001",
        email: "owner@omnibrief.local",
        auth_mode: "cookie",
      });
    }
    if (url.endsWith("/api/v1/news/brief/dates")) {
      return jsonResponse({
        timezone: "Asia/Ho_Chi_Minh",
        dates: [{ date: "2026-12-05", count: 3 }],
      });
    }
    if (url.includes("/api/v1/news/brief")) {
      const parsed = new URL(url, "http://localhost");
      const sourceType = parsed.searchParams.get("source_type");
      const filtered = sourceType
        ? articles.filter((item) => item.source_type === sourceType)
        : articles;
      return jsonResponse({
        date: "2026-12-05",
        timezone: "Asia/Ho_Chi_Minh",
        total: filtered.length,
        limit: 50,
        offset: 0,
        articles: filtered,
        facets: {
          categories: ["AI Video", "Reddit Discussions", "X KOL"],
          source_types: ["reddit", "x_kol", "youtube"],
          sources: [],
          tags: ["attention", "tokenizer", "training"],
        },
      });
    }
    if (url.endsWith("/api/v1/news/sync/latest")) {
      return jsonResponse({ run: null });
    }
    if (url.endsWith("/api/v1/news/sources") && method === "GET") {
      return jsonResponse({
        sources: [
          {
            id: "src-x",
            name: "Andrej Karpathy (X)",
            source_type: "x_kol",
            url: "https://x.com/karpathy",
            category: "X KOL",
            is_enabled: false,
            is_custom: false,
            last_fetched_at: null,
          },
        ],
        total: 1,
      });
    }
    if (url.endsWith("/api/v1/news/sources/src-x") && method === "PATCH") {
      return jsonResponse({
        id: "src-x",
        name: "Andrej Karpathy (X)",
        source_type: "x_kol",
        url: "https://x.com/karpathy",
        category: "X KOL",
        is_enabled: true,
        is_custom: false,
        last_fetched_at: null,
      });
    }
    if (url.endsWith("/api/v1/news/sources") && method === "POST") {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      createdPayloads.push(body);
      return jsonResponse(
        {
          id: "33333333-3333-3333-3333-333333333333",
          name: body.name,
          source_type: body.source_type ?? "rss",
          url: "https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ",
          category: body.category ?? "YouTube",
          is_enabled: true,
          is_custom: true,
          last_fetched_at: null,
        },
        201,
      );
    }
    if (url.endsWith("/api/v1/news/scraper-credentials") && method === "GET") {
      return jsonResponse({ credentials });
    }
    if (url.endsWith("/api/v1/news/scraper-credentials/x") && method === "PUT") {
      credentials = credentials.map((item) =>
        item.provider === "x"
          ? {
              ...item,
              status: "connected",
              status_detail: null,
              cookie_count: 2,
              updated_at: "2026-12-05T11:00:00Z",
            }
          : item,
      );
      return jsonResponse(credentials.find((item) => item.provider === "x"));
    }
    if (url.endsWith("/api/v1/news/scraper-credentials/x/interactive-login") && method === "POST") {
      credentials = credentials.map((item) =>
        item.provider === "x"
          ? {
              ...item,
              status: "connected",
              status_detail: null,
              cookie_count: 2,
              updated_at: "2026-12-05T11:30:00Z",
            }
          : item,
      );
      return jsonResponse(credentials.find((item) => item.provider === "x"));
    }
    if (url.endsWith("/api/v1/news/scraper-credentials/x") && method === "DELETE") {
      credentials = credentials.map((item) =>
        item.provider === "x"
          ? {
              ...item,
              status: "not_configured",
              status_detail: null,
              cookie_count: 0,
              last_verified_at: null,
              updated_at: null,
            }
          : item,
      );
      return new Response(null, { status: 204 });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { createdPayloads };
}

describe("Phase 1.5 Sources, Signal Badges, and Scraper Auth UI", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("renders YouTube, Reddit, and X Builders badges + filters and manages Scraper Auth cookies", async () => {
    const { createdPayloads } = installPhase15Mocks();

    render(<App />);
    const user = userEvent.setup({ delay: null });

    expect(await screen.findByText("Tokenization Deep Dive")).toBeInTheDocument();
    expect(screen.getByText("Transcript")).toBeInTheDocument();
    expect(screen.getByText("125,400 views")).toBeInTheDocument();
    expect(screen.getByText("r/MachineLearning")).toBeInTheDocument();
    expect(screen.getByText("310 pts")).toBeInTheDocument();
    expect(screen.getByText("@karpathy")).toBeInTheDocument();
    expect(screen.getByText("4,200 likes")).toBeInTheDocument();

    // Filter pill for X Builders
    await user.click(screen.getByRole("button", { name: /^X Builders$/i }));
    await waitFor(() => {
      expect(screen.queryByText("Tokenization Deep Dive")).not.toBeInTheDocument();
    });
    expect(screen.getByText("@karpathy: Minimalist LLM training recipes")).toBeInTheDocument();

    // Open Sources modal and add a YouTube source
    await user.click(screen.getByRole("button", { name: /^sources$/i }));
    const dialog = await screen.findByRole("dialog", { name: /sources/i });

    await user.selectOptions(within(dialog).getByLabelText(/source type/i), "youtube");
    expect(within(dialog).getByLabelText(/youtube channel url/i)).toBeInTheDocument();

    await user.type(within(dialog).getByLabelText(/source name/i), "Karpathy");
    await user.type(
      within(dialog).getByLabelText(/youtube channel url/i),
      "https://www.youtube.com/channel/UCXUPKJO5MZQN11PqgIvyuvQ",
    );
    await user.click(within(dialog).getByRole("button", { name: /add source/i }));

    await waitFor(() => {
      expect(createdPayloads).toHaveLength(1);
    });
    expect(createdPayloads[0].source_type).toBe("youtube");

    // Switch to Scraper Auth tab, inspect reauth_required, save new X cookies, and clear inputs
    await user.click(within(dialog).getByRole("tab", { name: /scraper auth/i }));
    expect(await within(dialog).findByText("Re-auth Required")).toBeInTheDocument();
    expect(
      within(dialog).getByText("X session expired; please update cookies."),
    ).toBeInTheDocument();

    const authInput = within(dialog).getByLabelText("auth_token");
    const ct0Input = within(dialog).getByLabelText("ct0");
    await user.type(authInput, "fresh-auth-token");
    await user.type(ct0Input, "fresh-ct0-token");
    await user.click(within(dialog).getByRole("button", { name: /save x cookies/i }));

    expect(await within(dialog).findByText("Connected")).toBeInTheDocument();
    expect(authInput).toHaveValue("");
    expect(ct0Input).toHaveValue("");

    await user.click(within(dialog).getByRole("button", { name: /remove x cookies/i }));
    await waitFor(() => {
      expect(within(dialog).getAllByText("Not Configured")).toHaveLength(2);
    });

    // Switch back to Sources, enable paused x_kol source -> triggers inline X login prompt
    await user.click(within(dialog).getByRole("tab", { name: /^sources$/i }));
    await user.click(within(dialog).getByRole("switch", { name: /toggle andrej karpathy \(x\)/i }));
    const configBtn = await within(dialog).findByRole("button", { name: /configure x login/i });
    await user.click(configBtn);

    // Click interactive Chromium sign-in button in Scraper Auth tab -> Connected
    await user.click(
      await within(dialog).findByRole("button", { name: /sign in to x \(open browser\)/i }),
    );
    expect(await within(dialog).findByText("Connected")).toBeInTheDocument();
  });
});
