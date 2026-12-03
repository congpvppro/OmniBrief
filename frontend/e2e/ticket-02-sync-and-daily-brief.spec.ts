import { expect, test } from "@playwright/test";

test.describe("Ticket 02 Regression: RSS Sync Now, Daily Brief & DB Outage Recovery", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("syncs RSS articles, deduplicates Stage 1, persists across reload, opens Reader, and recovers from 503", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByText("No curated articles yet")).toBeVisible();

    // Trigger real backend RSS sync -> Stage 1 dedup -> Vietnamese curation.
    await page.getByRole("button", { name: "Sync Now" }).click();

    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();
    await expect(
      page.getByText("OpenAI công bố cơ chế adaptive compute giúp tăng độ chính xác suy luận."),
    ).toBeVisible();
    await expect(page.getByText("9/10")).toBeVisible();
    await expect(page.getByText("2 articles")).toBeVisible();
    await expect(page.getByText(/Synced · 2 curated · 2 deduped/)).toBeVisible();

    // Reload browser page and verify persisted Daily Brief still loads cleanly.
    await page.reload();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();

    // Open Article Reader and check Vietnamese long takeaways + safe external link.
    await page.getByRole("button", { name: /Adaptive Compute Reasoning Release/i }).click();
    const reader = page.getByLabel("Article Reader");
    await expect(reader.getByText(/Cải thiện độ chính xác trên benchmark/i)).toBeVisible();
    const sourceLink = reader.getByRole("link", { name: "Read original source" });
    await expect(sourceLink).toHaveAttribute(
      "href",
      "https://openai.com/news/adaptive-reasoning",
    );
    await expect(sourceLink).toHaveAttribute("rel", "noopener noreferrer");

    // Simulate PostgreSQL 503 outage across initial StrictMode reload, then restore before Retry.
    let outageActive = true;
    await page.route("**/api/v1/news/brief*", async (route) => {
      if (outageActive) {
        await route.fulfill({
          status: 503,
          contentType: "application/problem+json",
          body: JSON.stringify({
            type: "https://omnibrief.local/problems/database-unavailable",
            title: "Database unavailable",
            status: 503,
            detail:
              "Database is currently unavailable. Check PostgreSQL connectivity and APP_DATABASE_URL.",
            code: "DATABASE_UNAVAILABLE",
            trace_id: "e2e-trace-503",
          }),
        });
        return;
      }
      await route.continue();
    });

    await page.reload();
    await expect(page.getByRole("alert")).toContainText("Database is currently unavailable.");

    outageActive = false;
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
  });
});
