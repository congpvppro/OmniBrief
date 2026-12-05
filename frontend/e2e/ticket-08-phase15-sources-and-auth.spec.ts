import { expect, test } from "@playwright/test";

test.describe("Phase 1.5 E2E: YouTube, Reddit Fallback, X KOL Builders & Encrypted Scraper Auth", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset?scenario=phase15");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("configures X cookies in Scraper Auth, enables X KOL source, syncs all 3 Phase 1.5 types, and filters Daily Brief", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

    // Open Sources modal -> inspect seeded Phase 1.5 sources -> enable Andrej Karpathy (X)
    await page.getByRole("button", { name: "Sources" }).click();
    const dialog = page.getByRole("dialog", { name: "Sources" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("24 enabled · 27 total")).toBeVisible();

    const xSwitch = dialog.getByRole("switch", { name: "Toggle Andrej Karpathy (X)" });
    await expect(xSwitch).toHaveAttribute("aria-checked", "false");
    await xSwitch.click();
    await expect(xSwitch).toHaveAttribute("aria-checked", "true");

    // Switch to Scraper Auth tab, verify Not Configured -> save valid encrypted X cookies -> Connected
    await dialog.getByRole("tab", { name: "Scraper Auth" }).click();
    await expect(dialog.getByText("Not Configured").first()).toBeVisible();

    await dialog.getByLabel("auth_token").fill("valid-auth");
    await dialog.getByLabel("ct0").fill("valid-ct0");
    await dialog.getByRole("button", { name: "Save X Cookies" }).click();
    await expect(dialog.getByText("Connected")).toBeVisible();
    await expect(dialog.getByLabel("auth_token")).toHaveValue("");

    await dialog.getByRole("button", { name: "Close sources" }).click();
    await expect(dialog).toBeHidden();

    // Sync Now collects YouTube (Transcript), Reddit (Playwright 403 fallback), and X KOL (cookies verified)
    await page.getByRole("button", { name: "Sync Now" }).click();

    await expect(page.getByText("Tokenization Deep Dive")).toBeVisible();
    await expect(page.getByText("Transcript")).toBeVisible();
    await expect(page.getByText("FlashAttention-4 Warp Specialization")).toBeVisible();
    await expect(page.getByText("412 pts")).toBeVisible();
    await expect(page.getByText("@karpathy: Minimalist LLM training recipes")).toBeVisible();
    await expect(page.getByText("4,200 likes")).toBeVisible();

    // Filter pills work cleanly across YouTube, Reddit, and X Builders
    const categories = page.getByRole("group", { name: "Source categories" });
    await categories.getByRole("button", { name: "YouTube", exact: true }).click();
    await expect(page.getByText("Tokenization Deep Dive")).toBeVisible();
    await expect(page.getByText("FlashAttention-4 Warp Specialization")).toHaveCount(0);

    await categories.getByRole("button", { name: "Reddit", exact: true }).click();
    await expect(page.getByText("FlashAttention-4 Warp Specialization")).toBeVisible();
    await expect(page.getByText("Tokenization Deep Dive")).toHaveCount(0);

    await categories.getByRole("button", { name: "X Builders", exact: true }).click();
    await expect(page.getByText("@karpathy: Minimalist LLM training recipes")).toBeVisible();
    await expect(page.getByText("FlashAttention-4 Warp Specialization")).toHaveCount(0);
  });
});
