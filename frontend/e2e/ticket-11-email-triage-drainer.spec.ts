import { expect, test } from "@playwright/test";

test.describe("Ticket 11 E2E: Email Triage Drainer, Progress, 429 Cooldown & Stats", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("enforces auth 401, renders Start sorting, active triage progress bar, 429 cooldown next_retry_at, and footer stats", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated triage/start & stats return 401 RFC 9457.
    for (const [method, path] of [
      ["POST", "/api/v1/email/triage/start"],
      ["GET", "/api/v1/email/stats"],
    ] as const) {
      const resp = await request.fetch(path, { method });
      expect(resp.status()).toBe(401);
      const body = await resp.json();
      expect(body.code).toBe("AUTH_REQUIRED");
    }

    // 2. Seed connected Gmail + 3 pending unclassified emails.
    const seedResp = await request.post("/api/v1/test/email/seed-pending-triage");
    expect(seedResp.ok()).toBeTruthy();

    // 3. Sign in and open Emails tab -> Start sorting button visible.
    await page.goto("/?tab=emails");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Emails" })).toBeVisible();
    await expect(page.getByRole("button", { name: /start sorting \(3\)/i })).toBeVisible();
    await expect(page.getByTestId("email-triage-footer")).toContainText("Pending: 3");

    // 4. Active triage state renders live Triage progress bar.
    const activeResp = await request.post("/api/v1/test/email/set-triage-active");
    expect(activeResp.ok()).toBeTruthy();
    await page.reload();
    await expect(page.getByText(/Triaging emails · 1\/3 classified/i)).toBeVisible();
    await expect(page.getByRole("progressbar", { name: /email triage progress/i })).toBeVisible();

    // 5. Reset to pending + arm simulated HTTP 429 on first classifier call.
    await request.post("/api/v1/test/email/seed-pending-triage");
    await request.post("/api/v1/test/email/set-triage-rate-limit?remaining=1");
    await page.reload();

    await page.getByRole("button", { name: /start sorting \(3\)/i }).click();
    await expect(page.getByText(/paused for classifier rate limit \(HTTP 429\)/i)).toBeVisible();
    await expect(page.getByText(/Next retry at/i)).toBeVisible();

    // 6. Resume now wakes drainer, completes all 3 classifications, and updates badges + footer.
    await page.getByRole("button", { name: /resume now/i }).click();

    await expect(page.getByTestId("email-triage-footer")).toContainText("Classified: 3", {
      timeout: 5000,
    });
    await expect(page.getByTestId("email-triage-footer")).toContainText("Agreement: 100%");
    await expect(page.getByTestId("email-triage-footer")).toContainText("Est. cost: $0.0000");

    await expect(page.getByText("Low confidence")).toBeVisible();
    await expect(page.getByText("career").first()).toBeVisible();
    await expect(page.getByText("school").first()).toBeVisible();
    await expect(page.getByText("finance").first()).toBeVisible();
  });
});
