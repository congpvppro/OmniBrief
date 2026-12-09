import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SOURCE_OPENAI_ID = "11111111-1111-1111-1111-111111111111";
const SOURCE_HF_ID = "22222222-2222-2222-2222-222222222222";
const SOURCE_HN_ID = "33333333-3333-3333-3333-333333333333";
const SOURCE_GH_ID = "44444444-4444-4444-4444-444444444444";

const MULTI_SOURCE_ARTICLES = [
  {
    id: "aaaa1111-1111-1111-1111-111111111111",
    source_id: SOURCE_HF_ID,
    source_type: "hf_papers",
    source_name: "Hugging Face Daily Papers",
    canonical_url: "https://huggingface.co/papers/2612.04242",
    title: "Sparse Routing Transformers",
    summary: "Bài báo đề xuất cơ chế định tuyến thưa giảm chi phí suy luận.",
    long_summary: "- Giảm 40% FLOPs trên chuỗi dài.",
    tags: ["transformers", "paper"],
    importance_score: 9,
    signal_heat_count: 1,
    related_sources: [],
    metadata: {
      upvotes: 94,
      comments: 14,
      paper_id: "2612.04242",
      arxiv_url: "https://arxiv.org/abs/2612.04242",
    },
    published_at: "2026-12-03T10:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
  {
    id: "bbbb2222-2222-2222-2222-222222222222",
    source_id: SOURCE_HN_ID,
    source_type: "hacker_news",
    source_name: "Hacker News",
    canonical_url: "https://example.com/zero-copy-kv",
    title: "Show HN: Zero-Copy KV Cache Engine",
    summary: "Thảo luận HN về engine KV cache tối ưu bộ nhớ GPU.",
    long_summary: null,
    tags: ["kv-cache", "inference"],
    importance_score: 8,
    signal_heat_count: 1,
    related_sources: [],
    metadata: {
      points: 215,
      comments: 64,
      discussion_url: "https://news.ycombinator.com/item?id=99001",
    },
    published_at: "2026-12-03T09:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
  {
    id: "cccc3333-3333-3333-3333-333333333333",
    source_id: SOURCE_GH_ID,
    source_type: "github_trending",
    source_name: "GitHub Trending",
    canonical_url: "https://github.com/acme-ai/kv-engine",
    title: "acme-ai/kv-engine",
    summary: "Repo Python triển khai KV cache tốc độ cao cho LLM.",
    long_summary: null,
    tags: ["open-source", "python"],
    importance_score: 8,
    signal_heat_count: 1,
    related_sources: [],
    metadata: {
      repo_full_name: "acme-ai/kv-engine",
      language: "Python",
      stars: 8420,
      forks: 610,
      stars_today: 510,
    },
    published_at: "2026-12-03T08:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
  {
    id: "dddd4444-4444-4444-4444-444444444444",
    source_id: SOURCE_OPENAI_ID,
    source_type: "rss",
    source_name: "OpenAI News",
    canonical_url: "https://openai.com/news/routing",
    title: "OpenAI Adaptive Routing",
    summary: "OpenAI công bố kiến trúc điều phối mô hình mới.",
    long_summary: null,
    tags: ["routing"],
    importance_score: 7,
    signal_heat_count: 1,
    related_sources: [],
    metadata: {},
    published_at: "2026-12-03T07:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
];

const MULTI_SOURCE_FACETS = {
  categories: ["AI Labs", "AI Research", "Community", "Open Source"],
  source_types: ["github_trending", "hacker_news", "hf_papers", "rss"],
  sources: [
    {
      id: SOURCE_GH_ID,
      name: "GitHub Trending",
      source_type: "github_trending",
      category: "Open Source",
    },
    {
      id: SOURCE_HN_ID,
      name: "Hacker News",
      source_type: "hacker_news",
      category: "Community",
    },
    {
      id: SOURCE_HF_ID,
      name: "Hugging Face Daily Papers",
      source_type: "hf_papers",
      category: "AI Research",
    },
    {
      id: SOURCE_OPENAI_ID,
      name: "OpenAI News",
      source_type: "rss",
      category: "AI Labs",
    },
  ],
  tags: ["inference", "kv-cache", "open-source", "paper", "python", "routing", "transformers"],
};

describe("Ticket 06: Multi-Source Filtering & Signal Metadata", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("filters across AI Labs & Blogs, HF Papers, Hacker News, and GitHub Trending while rendering source signals", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const rawUrl = typeof input === "string" ? input : input.toString();
      const parsed = new URL(rawUrl, "http://localhost");

      if (parsed.pathname === "/api/v1/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (parsed.pathname === "/api/v1/news/sync/latest") {
        return jsonResponse({ run: null });
      }
      if (parsed.pathname === "/api/v1/news/brief/dates") {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [{ date: "2026-12-03", count: 4 }],
        });
      }
      if (parsed.pathname === "/api/v1/news/brief") {
        const sourceType = parsed.searchParams.get("source_type");
        const filtered = sourceType
          ? MULTI_SOURCE_ARTICLES.filter((art) => art.source_type === sourceType)
          : MULTI_SOURCE_ARTICLES;
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: filtered.length,
          limit: 50,
          offset: 0,
          articles: filtered,
          facets: MULTI_SOURCE_FACETS,
        });
      }
      throw new Error(`Unexpected fetch: ${rawUrl}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup({ delay: null });

    expect(await screen.findByText("Sparse Routing Transformers")).toBeInTheDocument();
    expect(screen.getByText("Show HN: Zero-Copy KV Cache Engine")).toBeInTheDocument();
    expect(screen.getByText("acme-ai/kv-engine")).toBeInTheDocument();
    expect(screen.getByText("OpenAI Adaptive Routing")).toBeInTheDocument();

    // Source-specific signals rendered on cards
    expect(screen.getByText("94 upvotes")).toBeInTheDocument();
    expect(screen.getByText("215 pts")).toBeInTheDocument();
    expect(screen.getByText("64 comments")).toBeInTheDocument();
    expect(screen.getByText("8,420 stars")).toBeInTheDocument();
    expect(screen.getByText("Python")).toBeInTheDocument();

    // Filter pills exist and filter cleanly
    const filterGroup = screen.getByRole("group", { name: /source categories/i });
    await user.click(within(filterGroup).getByRole("button", { name: "Hacker News" }));
    await waitFor(() => {
      expect(screen.queryByText("Sparse Routing Transformers")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Show HN: Zero-Copy KV Cache Engine")).toBeInTheDocument();

    // Open HN article in Reader and verify HN discussion link + points
    await user.click(screen.getByRole("button", { name: /Show HN: Zero-Copy KV Cache Engine/i }));
    const reader = screen.getByLabelText("Article Reader");
    expect(within(reader).getByText("215 pts")).toBeInTheDocument();
    const hnLink = within(reader).getByRole("link", { name: /hn discussion/i });
    expect(hnLink).toHaveAttribute("href", "https://news.ycombinator.com/item?id=99001");
    expect(hnLink).toHaveAttribute("rel", "noopener noreferrer");

    // Switch to HF Papers
    await user.click(within(filterGroup).getByRole("button", { name: "HF Papers" }));
    expect(await screen.findByText("Sparse Routing Transformers")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Sparse Routing Transformers/i }));
    const hfReader = screen.getByLabelText("Article Reader");
    expect(within(hfReader).getByText("94 upvotes")).toBeInTheDocument();
    expect(within(hfReader).getByRole("link", { name: /view on arxiv/i })).toHaveAttribute(
      "href",
      "https://arxiv.org/abs/2612.04242",
    );

    // Switch to GitHub Trending
    await user.click(within(filterGroup).getByRole("button", { name: "GitHub Trending" }));
    expect(await screen.findByText("acme-ai/kv-engine")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /acme-ai\/kv-engine/i }));
    const ghReader = screen.getByLabelText("Article Reader");
    expect(within(ghReader).getByText("8,420 stars")).toBeInTheDocument();
    expect(within(ghReader).getByText("+510 today")).toBeInTheDocument();
    expect(within(ghReader).getByText("Python")).toBeInTheDocument();

    // Switch to AI Labs & Blogs
    await user.click(within(filterGroup).getByRole("button", { name: "AI Labs & Blogs" }));
    expect(await screen.findByText("OpenAI Adaptive Routing")).toBeInTheDocument();
    expect(screen.queryByText("acme-ai/kv-engine")).not.toBeInTheDocument();
  });
});
