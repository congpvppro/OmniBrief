import { expect, test } from "@playwright/test";

test.describe("Ticket 09 E2E: Read-Only Gmail OAuth Lifecycle & Connection UI", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("enforces auth 401 and completes Connect, Reconnect on needs_reauth, and Disconnect keep/purge", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /api/v1/email/connection returns 401 RFC 9457.
    const unauthResp = await request.get("/api/v1/email/connection");
    expect(unauthResp.status()).toBe(401);
    const unauthJson = await unauthResp.json();
    expect(unauthJson.code).toBe("AUTH_REQUIRED");

    // 2. Sign in as Owner and navigate to Emails tab.
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await page.getByRole("button", { name: /emails/i }).click();

    await expect(page.getByRole("heading", { name: "Emails" })).toBeVisible();
    await expect(page.getByText("Connect your Gmail inbox")).toBeVisible();

    // 3. Connect Gmail via mock OAuth 2.0 consent -> callback -> ?tab=emails Connected state.
    await page.getByRole("button", { name: /connect gmail/i }).click();
    await expect(page).toHaveURL(/tab=emails/);
    await expect(page.getByText("Gmail connected")).toBeVisible();
    await expect(page.getByText("owner.inbox@gmail.com").first()).toBeVisible();
    await expect(page.getByText("Scope: gmail.readonly")).toBeVisible();

    // 4. Simulate 7-day invalid_grant -> needs_reauth while preserving local emails.
    const reauthResp = await request.post("/api/v1/test/email/set-needs-reauth");
    expect(reauthResp.ok()).toBeTruthy();
    await page.reload();

    await expect(page.getByRole("alert")).toContainText(/authorization expired/i);
    await expect(page.getByText("Local email history preserved")).toBeVisible();

    // One-click Reconnect Gmail restores Connected status and keeps local emails.
    await page.getByRole("button", { name: /reconnect gmail/i }).click();
    await expect(page.getByText("Gmail connected")).toBeVisible();
    let stateResp = await request.get("/api/v1/test/email/state");
    let stateJson = await stateResp.json();
    expect(stateJson.status).toBe("connected");
    expect(stateJson.email_count).toBe(1);

    // 5. Disconnect keeping local data by default (purge_data=false).
    await page.getByRole("button", { name: /disconnect gmail/i }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.getByRole("button", { name: /^confirm disconnect$/i }).click();

    await expect(page.getByText("Connect your Gmail inbox")).toBeVisible();
    stateResp = await request.get("/api/v1/test/email/state");
    stateJson = await stateResp.json();
    expect(stateJson.status).toBe("disconnected");
    expect(stateJson.email_count).toBe(1);

    // 6. Reconnect then Disconnect with opt-in purge_data=true removes local emails.
    await page.getByRole("button", { name: /connect gmail/i }).click();
    await expect(page.getByText("Gmail connected")).toBeVisible();

    await page.getByRole("button", { name: /disconnect gmail/i }).click();
    await page.getByRole("checkbox", { name: /purge.*local emails/i }).check();
    await page.getByRole("button", { name: /^confirm disconnect$/i }).click();

    await expect(page.getByText("Connect your Gmail inbox")).toBeVisible();
    stateResp = await request.get("/api/v1/test/email/state");
    stateJson = await stateResp.json();
    expect(stateJson.status).toBe("disconnected");
    expect(stateJson.email_count).toBe(0);
  });
});
