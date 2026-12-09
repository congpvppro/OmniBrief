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

const SOURCE_OPENAI_ID = "22222222-2222-2222-2222-222222222222";
const SOURCE_SIMON_ID = "33333333-3333-3333-3333-333333333333";
const SOURCE_BAIR_ID = "44444444-4444-4444-4444-444444444444";

const TODAY_ARTICLES = [
  {
    id: "11111111-1111-1111-1111-111111111111",
    source_id: SOURCE_OPENAI_ID,
    source_type: "rss",
    source_name: "OpenAI News",
    canonical_url: "https://openai.com/news/adaptive-reasoning",
    title: "Adaptive Compute Reasoning Update",
    summary: "OpenAI ra mắt cải tiến suy luận giúp tối ưu hiệu năng lập trình.",
    long_summary: "- Tăng độ chính xác benchmark.\n- Giảm độ trễ suy luận.",
    tags: ["reasoning", "llm"],
    importance_score: 9,
    signal_heat_count: 2,
    published_at: "2026-12-03T10:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
  {
    id: "55555555-5555-5555-5555-555555555555",
    source_id: SOURCE_SIMON_ID,
    source_type: "rss",
    source_name: "Simon Willison's Weblog",
    canonical_url: "https://simonwillison.net/2026/dec/3/tool-evals",
    title: "Deterministic Evals for Tool Calling",
    summary: "Tổng hợp kinh nghiệm xây dựng bộ kiểm thử ổn định cho tool-calling agent.",
    long_summary: null,
    tags: ["evals", "agents"],
    importance_score: 7,
    signal_heat_count: 1,
    published_at: "2026-12-03T08:00:00Z",
    fetched_at: "2026-12-03T11:00:00Z",
  },
];

const YESTERDAY_ARTICLE = {
  id: "66666666-6666-6666-6666-666666666666",
  source_id: SOURCE_BAIR_ID,
  source_type: "rss",
  source_name: "BAIR Blog",
  canonical_url: "https://bair.berkeley.edu/blog/sparse-kernels",
  title: "Sparse Attention Kernel Benchmarks",
  summary: "Nhóm BAIR công bố benchmark kernel attention thưa giúp giảm bộ nhớ GPU.",
  long_summary: "- Giảm 45% VRAM trên chuỗi dài.",
  tags: ["kernels", "attention"],
  importance_score: 8,
  signal_heat_count: 1,
  published_at: "2026-12-02T09:00:00Z",
  fetched_at: "2026-12-02T10:00:00Z",
};

const TODAY_FACETS = {
  categories: ["AI Labs", "Engineering Blogs"],
  source_types: ["rss"],
  sources: [
    {
      id: SOURCE_OPENAI_ID,
      name: "OpenAI News",
      source_type: "rss",
      category: "AI Labs",
    },
    {
      id: SOURCE_SIMON_ID,
      name: "Simon Willison's Weblog",
      source_type: "rss",
      category: "Engineering Blogs",
    },
  ],
  tags: ["agents", "evals", "llm", "reasoning"],
};

describe("Ticket 03: Article Reader Progressive Disclosure & Daily Brief Filtering", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("supports date switching, category/source/tag filtering, keyboard search shortcut, and filter reset", async () => {
    const briefRequests: URL[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const rawUrl = typeof input === "string" ? input : input.toString();
      const parsedUrl = new URL(rawUrl, "http://localhost");

      if (parsedUrl.pathname === "/api/v1/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (parsedUrl.pathname === "/api/v1/news/sync/latest") {
        return jsonResponse({ run: null });
      }
      if (parsedUrl.pathname === "/api/v1/news/brief/dates") {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [
            { date: "2026-12-03", count: 2 },
            { date: "2026-12-02", count: 1 },
          ],
        });
      }
      if (parsedUrl.pathname === "/api/v1/news/brief") {
        briefRequests.push(parsedUrl);
        const dateParam = parsedUrl.searchParams.get("date");
        const categoryParam = parsedUrl.searchParams.get("category");
        const sourceIdParam = parsedUrl.searchParams.get("source_id");
        const tagParam = parsedUrl.searchParams.get("tag");
        const qParam = parsedUrl.searchParams.get("q");

        if (dateParam === "2026-12-02") {
          return jsonResponse({
            date: "2026-12-02",
            timezone: "Asia/Ho_Chi_Minh",
            total: 1,
            limit: 50,
            offset: 0,
            articles: [YESTERDAY_ARTICLE],
            facets: {
              categories: ["AI Research"],
              source_types: ["rss"],
              sources: [
                {
                  id: SOURCE_BAIR_ID,
                  name: "BAIR Blog",
                  source_type: "rss",
                  category: "AI Research",
                },
              ],
              tags: ["attention", "kernels"],
            },
          });
        }

        let items = [...TODAY_ARTICLES];
        if (categoryParam === "Engineering Blogs") {
          items = [TODAY_ARTICLES[1]];
        } else if (categoryParam === "AI Labs") {
          items = [TODAY_ARTICLES[0]];
        }
        if (sourceIdParam) {
          items = items.filter((item) => item.source_id === sourceIdParam);
        }
        if (tagParam) {
          items = items.filter((item) => item.tags.includes(tagParam));
        }
        if (qParam) {
          const needle = qParam.toLowerCase();
          items = items.filter(
            (item) =>
              item.title.toLowerCase().includes(needle) ||
              item.summary.toLowerCase().includes(needle),
          );
        }

        return jsonResponse({
          date: dateParam ?? "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: items.length,
          limit: 50,
          offset: 0,
          articles: items,
          facets: TODAY_FACETS,
        });
      }
      throw new Error(`Unexpected fetch: ${rawUrl}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();
    expect(screen.getByText("Deterministic Evals for Tool Calling")).toBeInTheDocument();

    // Switch to yesterday's Daily Brief via Date Switcher
    const datesGroup = screen.getByRole("group", { name: /daily brief dates/i });
    const yesterdayButton = within(datesGroup).getByRole("button", { name: /2026-12-02/i });
    await user.click(yesterdayButton);

    expect(await screen.findByText("Sparse Attention Kernel Benchmarks")).toBeInTheDocument();
    expect(screen.queryByText("Adaptive Compute Reasoning Update")).not.toBeInTheDocument();

    // Switch back to Recent / 2026-12-03
    await user.click(within(datesGroup).getByRole("button", { name: /2026-12-03/i }));
    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();

    // Filter by Category pill
    await user.click(screen.getByRole("button", { name: "Engineering Blogs" }));
    await waitFor(() => {
      expect(screen.queryByText("Adaptive Compute Reasoning Update")).not.toBeInTheDocument();
    });
    expect(screen.getByText("Deterministic Evals for Tool Calling")).toBeInTheDocument();

    // Reset back to All categories, then filter by Source and Tag
    await user.click(screen.getByRole("button", { name: "All" }));
    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter by source"), SOURCE_OPENAI_ID);
    await waitFor(() => {
      expect(screen.queryByText("Deterministic Evals for Tool Calling")).not.toBeInTheDocument();
    });

    await user.selectOptions(screen.getByLabelText("Filter by tag"), "llm");
    await waitFor(() => {
      expect(
        briefRequests.some(
          (req) =>
            req.searchParams.get("source_id") === SOURCE_OPENAI_ID &&
            req.searchParams.get("tag") === "llm",
        ),
      ).toBe(true);
    });

    // Focus search via Ctrl+K shortcut and type non-matching query -> empty filtered state
    await user.keyboard("{Control>}k{/Control}");
    const searchInput = screen.getByLabelText("Search articles");
    expect(searchInput).toHaveFocus();

    await user.type(searchInput, "nonexistent-keyword{Enter}");
    expect(await screen.findByText(/no matching articles/i)).toBeInTheDocument();

    // Reset filters restores all articles
    await user.click(screen.getByRole("button", { name: /reset filters/i }));
    expect(await screen.findByText("Adaptive Compute Reasoning Update")).toBeInTheDocument();
    expect(screen.getByText("Deterministic Evals for Tool Calling")).toBeInTheDocument();
  });

  it("uses progressive disclosure in ArticleReaderPane to fetch full sanitized text on demand and recovers from errors", async () => {
    let detailCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const rawUrl = typeof input === "string" ? input : input.toString();
      const parsedUrl = new URL(rawUrl, "http://localhost");

      if (parsedUrl.pathname === "/api/v1/auth/me") {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (parsedUrl.pathname === "/api/v1/news/sync/latest") {
        return jsonResponse({ run: null });
      }
      if (parsedUrl.pathname === "/api/v1/news/brief/dates") {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [{ date: "2026-12-03", count: 2 }],
        });
      }
      if (parsedUrl.pathname === "/api/v1/news/brief") {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 2,
          limit: 50,
          offset: 0,
          articles: TODAY_ARTICLES,
          facets: TODAY_FACETS,
        });
      }
      if (parsedUrl.pathname === `/api/v1/news/articles/${TODAY_ARTICLES[0].id}`) {
        detailCalls += 1;
        if (detailCalls === 1) {
          return problemResponse(503, "DATABASE_UNAVAILABLE", "Temporary detail outage.");
        }
        return jsonResponse({
          ...TODAY_ARTICLES[0],
          raw_content:
            "Paragraph one from extracted body.\n\nParagraph two with literal <script>alert(1)</script> text.",
          related_sources: [
            { source_name: "Ars Technica AI", url: "https://arstechnica.com/ai/adaptive" },
          ],
        });
      }
      throw new Error(`Unexpected fetch: ${rawUrl}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: /adaptive compute reasoning update/i }));
    const reader = screen.getByLabelText("Article Reader");

    // Collapsed by default — article detail endpoint NOT called yet
    expect(detailCalls).toBe(0);
    expect(within(reader).getByText(/Signal Heat: 2 sources/i)).toBeInTheDocument();
    const expandButton = within(reader).getByRole("button", {
      name: /show full extracted content/i,
    });
    expect(expandButton).toHaveAttribute("aria-expanded", "false");

    // First expand attempt hits 503 error -> shows retryable alert
    await user.click(expandButton);
    expect(await within(reader).findByRole("alert")).toHaveTextContent("Temporary detail outage.");

    await user.click(within(reader).getByRole("button", { name: /retry/i }));
    expect(await within(reader).findByText(/Paragraph one from extracted body/i)).toBeInTheDocument();
    expect(
      within(reader).getByText(/Paragraph two with literal <script>alert\(1\)<\/script> text\./i),
    ).toBeInTheDocument();
    // Ensure no real <script> element was injected into DOM
    expect(reader.querySelector("script")).toBeNull();
    // Signal Heat attribution rendered safely
    const siblingLink = within(reader).getByRole("link", { name: /ars technica ai/i });
    expect(siblingLink).toHaveAttribute("href", "https://arstechnica.com/ai/adaptive");
    expect(siblingLink).toHaveAttribute("rel", "noopener noreferrer");

    // Selecting a different article resets disclosure to collapsed
    await user.click(screen.getByRole("button", { name: /deterministic evals for tool calling/i }));
    const secondExpand = within(reader).getByRole("button", {
      name: /show full extracted content/i,
    });
    expect(secondExpand).toHaveAttribute("aria-expanded", "false");

    // Clicking the active article again toggles the reader closed; Escape and Close also close it
    await user.click(screen.getByRole("button", { name: /deterministic evals for tool calling/i }));
    expect(screen.queryByLabelText("Article Reader")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /adaptive compute reasoning update/i }));
    expect(screen.getByLabelText("Article Reader")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByLabelText("Article Reader")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /adaptive compute reasoning update/i }));
    const reopenedReader = screen.getByLabelText("Article Reader");
    const railHandle = screen.getByTestId("rail-resize-handle");
    railHandle.focus();
    await user.keyboard("{ArrowRight}");
    expect(window.localStorage.getItem("omnibrief_pane_rail_width")).toBe("248");
    await user.keyboard("{Home}");
    expect(window.localStorage.getItem("omnibrief_pane_rail_width")).toBeNull();

    await user.click(within(reopenedReader).getByRole("button", { name: /close reader/i }));
    expect(screen.queryByLabelText("Article Reader")).not.toBeInTheDocument();
  });
});
