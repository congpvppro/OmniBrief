import { expect, test } from "@playwright/test";

test.describe("Ticket 05 Regression: Source Management UI & SSRF-Safe Custom RSS", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("lists Sources, rejects SSRF and duplicate URLs inline, adds/toggles/removes custom RSS, and syncs enabled Sources", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

    // Open Sources modal from Daily Brief header
    await page.getByRole("button", { name: "Sources" }).click();
    const dialog = page.getByRole("dialog", { name: "Sources" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("16 enabled · 16 total")).toBeVisible();
    await expect(dialog.getByText("OpenAI News")).toBeVisible();

    // 1. SSRF URL rejections (loopback, metadata IP, redirect to metadata)
    const nameInput = dialog.getByLabel("Source name");
    const urlInput = dialog.getByLabel("RSS URL");
    const addButton = dialog.getByRole("button", { name: "Add Source" });

    for (const unsafeUrl of [
      "http://127.0.0.1:8080/feed.xml",
      "http://169.254.169.254/latest/meta-data/",
      "https://redirect-ssrf.example.com/feed.xml",
    ]) {
      await nameInput.fill("Unsafe Probe");
      await urlInput.fill(unsafeUrl);
      await addButton.click();
      await expect(dialog.getByRole("alert")).toBeVisible();
      await expect(urlInput).toHaveValue(unsafeUrl);
    }

    // 2. Add valid custom RSS Source
    await nameInput.fill("Custom AI Research");
    await urlInput.fill("https://custom-ai.example.com/feed.xml?utm_source=test");
    await addButton.click();

    await expect(dialog.getByText("Custom AI Research")).toBeVisible();
    await expect(dialog.getByText("https://custom-ai.example.com/feed.xml")).toBeVisible();
    await expect(dialog.getByText("17 enabled · 17 total")).toBeVisible();
    await expect(dialog.getByRole("alert")).toHaveCount(0);

    // 3. Reject duplicate canonical URL (409)
    await nameInput.fill("Duplicate Custom AI");
    await urlInput.fill("https://custom-ai.example.com/feed.xml");
    await addButton.click();
    await expect(dialog.getByRole("alert")).toContainText("already exists");

    // 4. Close Sources modal and verify custom Source participates in Sync Now
    await dialog.getByRole("button", { name: "Close sources" }).click();
    await expect(dialog).toBeHidden();

    await page.getByRole("button", { name: "Sync Now" }).click();
    await expect(page.getByText("Custom RSS Signal Breakthrough")).toBeVisible();

    // 5. Reload browser page, reopen Sources, toggle off & delete custom Source
    await page.reload();
    await page.getByRole("button", { name: "Sources" }).click();
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("Custom AI Research")).toBeVisible();

    const toggleSwitch = dialog.getByRole("switch", { name: "Toggle Custom AI Research" });
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "true");
    await toggleSwitch.click();
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "false");
    await expect(dialog.getByText("16 enabled · 17 total")).toBeVisible();

    await dialog.getByRole("button", { name: "Remove Custom AI Research" }).click();
    await expect(dialog.getByText("Custom AI Research")).toHaveCount(0);
    await expect(dialog.getByText("16 enabled · 16 total")).toBeVisible();
  });
});
