import { expect, test } from "@playwright/test";

test.describe("Ticket 10 E2E: Paced Gmail Sync & Plain-Text Reader Pane", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("connects Gmail, runs Fetch emails / Sync new / Fetch more, and renders sanitized plain-text body without XSS or pixels", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /api/v1/email/emails returns 401 RFC 9457.
    const unauthResp = await request.get("/api/v1/email/emails");
    expect(unauthResp.status()).toBe(401);
    const unauthJson = await unauthResp.json();
    expect(unauthJson.code).toBe("AUTH_REQUIRED");

    // 2. Sign in as Owner, switch to Emails, and connect Gmail.
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await page.getByRole("button", { name: /emails/i }).click();
    await page.getByRole("button", { name: /connect gmail/i }).click();
    await expect(page).toHaveURL(/tab=emails/);
    await expect(page.getByText("Gmail connected")).toBeVisible();

    // 3. Initial sync via Fetch emails.
    await page.getByRole("button", { name: /fetch emails/i }).first().click();
    await expect(page.getByText("Staff Engineer Interview Loop")).toBeVisible();
    await expect(page.getByText("Weekly AI Engineering Digest")).toBeVisible();
    await expect(page.getByText("Replied thread")).toBeVisible();

    // 4. Open HTML-only digest email and verify XSS / tracking pixel / href stripping.
    await page.getByText("Weekly AI Engineering Digest").click();
    const readerBody = page.getByTestId("email-reader-body");
    await expect(readerBody).toContainText("Sanitized HTML-only digest body.");
    await expect(readerBody).toContainText("Read the release notes.");
    await expect(readerBody).not.toContainText("tracker.invalid");
    await expect(readerBody).not.toContainText("evil.invalid");
    await expect(readerBody.locator("img")).toHaveCount(0);
    await expect(readerBody.locator("script")).toHaveCount(0);
    const xssTriggered = await page.evaluate(
      () => Boolean((window as unknown as { __emailXss?: boolean }).__emailXss),
    );
    expect(xssTriggered).toBe(false);

    // 5. Incremental Sync new fetches messageAdded via history.list.
    await page.getByRole("button", { name: /sync new/i }).click();
    await expect(page.getByText("Thesis Checkpoint Reminder")).toBeVisible();

    // 6. Fetch more pulls older batch.
    await page.getByRole("button", { name: /fetch more/i }).click();
    await expect(page.getByText("Monthly Statement Ready")).toBeVisible();

    // 7. Open in Gmail button points to read-only thread URL.
    await page.getByText("Staff Engineer Interview Loop").click();
    await expect(page.getByRole("link", { name: /open in gmail/i })).toHaveAttribute(
      "href",
      "https://mail.google.com/mail/u/0/#inbox/e2e-thread-init-1",
    );
  });
});
