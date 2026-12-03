import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const MERGED_ARTICLE = {
  id: "11111111-1111-1111-1111-111111111111",
  source_id: "22222222-2222-2222-2222-222222222222",
  source_type: "rss",
  source_name: "OpenAI News",
  canonical_url: "https://openai.com/news/adaptive-reasoning",
  title: "Adaptive Compute Reasoning Release",
  summary: "OpenAI công bố cơ chế suy luận mới.",
  long_summary: "- Cải thiện hiệu năng.",
  tags: ["reasoning", "llm"],
  importance_score: 9,
  signal_heat_count: 3,
  related_sources: [
    {
      source_name: "Anthropic News",
      source_type: "rss",
      canonical_url: "https://www.anthropic.com/news/adaptive-reasoning-coverage",
      title: "Industry Reaction to Adaptive Reasoning",
    },
    {
      source_name: "MIT Technology Review AI",
      source_type: "rss",
      canonical_url: "https://www.technologyreview.com/adaptive-reasoning",
      title: "MIT TR Analysis",
    },
  ],
  published_at: "2026-12-03T10:00:00Z",
  fetched_at: "2026-12-03T11:00:00Z",
};

const SINGLE_SOURCE_ARTICLE = {
  id: "33333333-3333-3333-3333-333333333333",
  source_id: "22222222-2222-2222-2222-222222222222",
  source_type: "rss",
  source_name: "Simon Willison's Weblog",
  canonical_url: "https://simonwillison.net/evals",
  title: "Single Source Evals Post",
  summary: "Ghi chú kỹ thuật về đánh giá agent.",
  long_summary: null,
  tags: ["evals"],
  importance_score: 6,
  signal_heat_count: 1,
  related_sources: [],
  published_at: "2026-12-03T08:00:00Z",
  fetched_at: "2026-12-03T11:00:00Z",
};

describe("Signal Heat Badge & Reader Provenance", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("displays +N sources Signal Heat pill on merged articles and renders sibling links in Reader", async () => {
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
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [{ date: "2026-12-03", count: 2 }],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 2,
          limit: 50,
          offset: 0,
          articles: [MERGED_ARTICLE, SINGLE_SOURCE_ARTICLE],
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByText("+2 sources")).toBeInTheDocument();
    expect(screen.queryByText("+0 sources")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /adaptive compute reasoning release/i }));
    const reader = screen.getByLabelText("Article Reader");
    expect(within(reader).getByText(/Signal Heat/i)).toBeInTheDocument();

    const siblingLink = within(reader).getByRole("link", { name: /anthropic news/i });
    expect(siblingLink).toHaveAttribute(
      "href",
      "https://www.anthropic.com/news/adaptive-reasoning-coverage",
    );
    expect(siblingLink).toHaveAttribute("rel", "noopener noreferrer");

    const mitLink = within(reader).getByRole("link", { name: /mit technology review ai/i });
    expect(mitLink).toHaveAttribute(
      "href",
      "https://www.technologyreview.com/adaptive-reasoning",
    );
  });
});
