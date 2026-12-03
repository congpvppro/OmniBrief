import { expect, test } from "@playwright/test";

test.describe("Ticket 06: Multi-Source Ingestion (HF Papers, Hacker News & GitHub Trending)", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset?scenario=multi_source");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("syncs all four source types, filters low-engagement items, filters by source category, and displays rich signals", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

    // Verify all 19 pre-seeded Sources (16 RSS + HF Papers + Hacker News + GitHub Trending)
    await page.getByRole("button", { name: "Sources" }).click();
    const dialog = page.getByRole("dialog", { name: "Sources" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("19 enabled · 19 total")).toBeVisible();
    await expect(dialog.getByText("Hugging Face Daily Papers")).toBeVisible();
    await expect(dialog.getByText("Hacker News")).toBeVisible();
    await expect(dialog.getByText("GitHub Trending")).toBeVisible();
    await dialog.getByRole("button", { name: "Close sources" }).click();
    await expect(dialog).toBeHidden();

    // Trigger Sync Now across RSS + HF Papers + Hacker News + GitHub Trending
    await page.getByRole("button", { name: "Sync Now" }).click();

    await expect(page.getByText("Sparse Routing Transformers")).toBeVisible();
    await expect(page.getByText("Show HN: Zero-Copy KV Cache Engine")).toBeVisible();
    await expect(page.getByText("acme-ai/kv-engine")).toBeVisible();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();

    // Low-engagement HN & HF items must be gated out before LLM curation
    await expect(page.getByText("Low-Signal HN Post Filtered Out")).toHaveCount(0);
    await expect(page.getByText("Low Upvote Paper Filtered Out")).toHaveCount(0);

    // Rich source-specific signals on cards
    await expect(page.getByText("94 upvotes")).toBeVisible();
    await expect(page.getByText("215 pts")).toBeVisible();
    await expect(page.getByText("64 comments")).toBeVisible();
    await expect(page.getByText("8,420 stars")).toBeVisible();
    const ghCard = page.getByRole("button", { name: /acme-ai\/kv-engine/i });
    await expect(ghCard.getByText("Python", { exact: true })).toBeVisible();

    // Filter across All / AI Labs & Blogs / HF Papers / Hacker News / GitHub Trending
    const filterGroup = page.getByRole("group", { name: "Source categories" });

    await filterGroup.getByRole("button", { name: "HF Papers" }).click();
    await expect(page.getByText("Sparse Routing Transformers")).toBeVisible();
    await expect(page.getByText("Show HN: Zero-Copy KV Cache Engine")).toHaveCount(0);
    await expect(page.getByText("acme-ai/kv-engine")).toHaveCount(0);

    await page.getByRole("button", { name: /Sparse Routing Transformers/i }).click();
    const reader = page.getByLabel("Article Reader");
    await expect(reader.getByText("94 upvotes")).toBeVisible();
    await expect(reader.getByRole("link", { name: "View on arXiv" })).toHaveAttribute(
      "href",
      "https://arxiv.org/abs/2612.04242",
    );

    await filterGroup.getByRole("button", { name: "Hacker News" }).click();
    await expect(page.getByText("Show HN: Zero-Copy KV Cache Engine")).toBeVisible();
    await expect(page.getByText("Sparse Routing Transformers")).toHaveCount(0);

    await page.getByRole("button", { name: /Show HN: Zero-Copy KV Cache Engine/i }).click();
    await expect(reader.getByText("215 pts")).toBeVisible();
    const hnLink = reader.getByRole("link", { name: "HN discussion" });
    await expect(hnLink).toHaveAttribute("href", "https://news.ycombinator.com/item?id=99001");
    await expect(hnLink).toHaveAttribute("rel", "noopener noreferrer");

    await filterGroup.getByRole("button", { name: "GitHub Trending" }).click();
    await expect(page.getByText("acme-ai/kv-engine")).toBeVisible();
    await expect(page.getByText("Show HN: Zero-Copy KV Cache Engine")).toHaveCount(0);

    await page.getByRole("button", { name: /acme-ai\/kv-engine/i }).click();
    await expect(reader.getByText("8,420 stars")).toBeVisible();
    await expect(reader.getByText("+510 today")).toBeVisible();
    await expect(reader.getByText("Python", { exact: true })).toBeVisible();

    await filterGroup.getByRole("button", { name: "AI Labs & Blogs" }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("acme-ai/kv-engine")).toHaveCount(0);

    await filterGroup.getByRole("button", { name: "All" }).click();
    const articleRegion = page.getByRole("region", { name: "Daily Brief articles" });
    await expect(articleRegion.getByText("Sparse Routing Transformers")).toBeVisible();
    await expect(articleRegion.getByText("acme-ai/kv-engine")).toBeVisible();
  });
});
