import { expect, test } from "@playwright/test";

test.describe("Ticket 04 Regression: Stage 2 Semantic Dedup & Signal Heat", () => {
  test("merges cross-source semantic duplicates into +1 source Signal Heat pill and sibling links", async ({
    page,
    request,
  }) => {
    const resetResp = await request.post("/api/v1/test/reset?scenario=signal_heat");
    expect(resetResp.ok()).toBeTruthy();

    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByText("No curated articles yet")).toBeVisible();

    await page.getByRole("button", { name: "Sync Now" }).click();

    // Primary OpenAI article + cross-source Anthropic article merged via Stage 2 -> +1 source
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();
    await expect(page.getByText("+1 source")).toBeVisible();
    await expect(page.getByText("2 articles")).toBeVisible();
    await expect(page.getByText(/Synced · 2 curated · 3 deduped/)).toBeVisible();

    // Separate duplicate card for Anthropic sibling must NOT exist in the Daily Brief list
    await expect(page.getByText("Anthropic Joins Adaptive Reasoning Benchmark")).toHaveCount(0);

    // Reload browser page and verify Signal Heat persists
    await page.reload();
    await expect(page.getByText("+1 source")).toBeVisible();

    // Open Article Reader and inspect Signal Heat sibling provenance links
    await page.getByRole("button", { name: /Adaptive Compute Reasoning Release/i }).click();
    const reader = page.getByLabel("Article Reader");
    await expect(reader.getByText(/Signal Heat/i)).toBeVisible();

    const siblingLink = reader.getByRole("link", { name: /Anthropic News/i });
    await expect(siblingLink).toHaveAttribute(
      "href",
      "https://www.anthropic.com/news/adaptive-reasoning-benchmark",
    );
    await expect(siblingLink).toHaveAttribute("rel", "noopener noreferrer");
  });
});
