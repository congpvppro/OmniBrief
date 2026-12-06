import { expect, test } from "@playwright/test";

test.describe("Ticket 07: Scheduler Live Status, Concurrent Sync Lock & 180-Day Retention", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("handles overlapping Sync Now cleanly, polls live running status across reload, and displays Last synced", async ({
    page,
    request,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByText("No curated articles yet")).toBeVisible();
    await expect(page.getByText("Not synced yet")).toBeVisible();

    // Start a background scheduled sync before clicking Sync Now in the browser.
    const startResp = await request.post("/api/v1/test/start-background-sync");
    expect(startResp.ok()).toBeTruthy();

    await page.getByRole("button", { name: "Sync Now" }).click();

    // Overlapping Sync Now returns the active run and shows live polling + status notice.
    await expect(page.getByRole("status")).toContainText("Sync is already in progress");
    await expect(page.getByRole("button", { name: /Syncing/i })).toBeDisabled();
    await expect(page.getByText(/Syncing enabled sources \(scheduled\)/)).toBeVisible();

    // Complete the active sync run; live polling must automatically refresh Daily Brief.
    const completeResp = await request.post("/api/v1/test/complete-active-sync");
    expect(completeResp.ok()).toBeTruthy();

    await expect(page.getByText("Scheduled Background Sync Article")).toBeVisible({
      timeout: 8000,
    });
    await expect(page.getByText(/Synced · 1 curated · 0 deduped · Last synced just now/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Sync Now" })).toBeEnabled();
    await expect(page.getByText("Sync is already in progress")).toHaveCount(0);

    // Reloading while a scheduled sync is running resumes live polling automatically.
    const startSecondResp = await request.post("/api/v1/test/start-background-sync");
    expect(startSecondResp.ok()).toBeTruthy();

    await page.reload();
    await expect(page.getByRole("button", { name: /Syncing/i })).toBeDisabled();
    await expect(page.getByText(/Syncing enabled sources \(scheduled\)/)).toBeVisible();

    const completeSecondResp = await request.post("/api/v1/test/complete-active-sync");
    expect(completeSecondResp.ok()).toBeTruthy();

    await expect(page.getByRole("button", { name: "Sync Now" })).toBeEnabled({ timeout: 8000 });
    await expect(page.getByText(/Last synced just now/)).toBeVisible();
  });

  test("purges expired 181-day articles while retaining 179-day history during Sync Now", async ({
    page,
    request,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

    const seedResp = await request.post("/api/v1/test/seed-retention");
    expect(seedResp.ok()).toBeTruthy();
    const { kept_id, expired_id } = (await seedResp.json()) as {
      kept_id: string;
      expired_id: string;
    };

    // Both articles exist prior to sync retention sweep.
    expect((await page.request.get(`/api/v1/news/articles/${kept_id}`)).status()).toBe(200);
    expect((await page.request.get(`/api/v1/news/articles/${expired_id}`)).status()).toBe(200);

    await page.getByRole("button", { name: "Sync Now" }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText(/Last synced just now/)).toBeVisible();

    // 179-day article is retained; 181-day expired article is purged.
    expect((await page.request.get(`/api/v1/news/articles/${kept_id}`)).status()).toBe(200);
    expect((await page.request.get(`/api/v1/news/articles/${expired_id}`)).status()).toBe(404);
  });
});
