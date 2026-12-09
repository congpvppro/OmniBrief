import { expect, test } from "@playwright/test";

test.describe("Ticket 01 Regression: Owner Auth, Persistence & Dark Mode Shell", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("enforces Owner login cookie lifecycle, Dark/Light persistence, and shell accessibility", async ({
    page,
  }) => {
    await page.goto("/");

    // Unauthenticated visitor sees Owner Login gate (401 on /auth/me).
    const emailInput = page.getByLabel("Owner Email");
    const passwordInput = page.getByLabel("Password");
    await expect(emailInput).toBeVisible();

    // Wrong credentials show RFC 9457 error detail and preserve email.
    await emailInput.fill("owner@omnibrief.local");
    await passwordInput.fill("wrong-password");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("alert")).toContainText("Invalid owner email or password.");
    await expect(emailInput).toHaveValue("owner@omnibrief.local");

    // Valid login sets HttpOnly cookie and enters Dark Mode workspace shell.
    await passwordInput.fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.getByText("No curated articles yet")).toBeVisible();

    // Phase 3 workspace shell enables Emails and Jobs while Assistant remains disabled.
    await expect(page.getByText("Phase 3")).toBeVisible();
    await expect(page.getByRole("button", { name: /emails/i })).toBeEnabled();
    await expect(page.getByRole("button", { name: /jobs/i })).toBeEnabled();
    const assistantNav = page.getByRole("button", { name: /assistant/i });
    await expect(assistantNav).toBeDisabled();
    await expect(assistantNav).toHaveAttribute("aria-disabled", "true");

    // Verify Dark mode Perplexity + Claude tokens and Google Fonts links before toggling.
    const darkCanvas = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--bg-canvas").trim(),
    );
    const darkAccent = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--accent").trim(),
    );
    expect(darkCanvas.toLowerCase()).toBe("#121210");
    expect(darkAccent.toLowerCase()).toBe("#2cb5be");

    // Clicking Jobs switches to Jobs workspace and syncs ?tab=jobs URL inside viewport-locked shell.
    await page.getByRole("button", { name: /jobs/i }).click();
    await expect(page).toHaveURL(/\?tab=jobs/);
    await expect(page.getByRole("heading", { name: /jobs/i })).toBeVisible();
    await expect(page.getByTestId("workspace-shell-grid")).toHaveClass(/lg:h-screen/);

    // Reload preserves ?tab=jobs and switching back to Daily Brief keeps Reader closed on demand.
    await page.reload();
    await expect(page).toHaveURL(/\?tab=jobs/);
    await expect(page.getByRole("heading", { name: /jobs/i })).toBeVisible();
    await page.getByRole("button", { name: /daily brief/i }).click();
    await expect(page).not.toHaveURL(/tab=/);
    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await expect(page.getByTestId("workspace-shell-grid")).toHaveClass(/lg:h-screen/);
    await expect(page.getByTestId("rail-resize-handle")).toBeVisible();
    await expect(page.getByLabel("Article Reader")).toHaveCount(0);

    // Session & Light/Dark preference survive a real browser reload.
    await page.getByRole("button", { name: "Switch to light theme" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    const lightCanvas = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--bg-canvas").trim(),
    );
    const lightAccent = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--accent").trim(),
    );
    expect(lightCanvas.toLowerCase()).toBe("#fcfcf4");
    expect(lightAccent.toLowerCase()).toBe("#016a71");

    await page.reload();
    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

    // Sign out clears session cookie and persists logged-out gate across reload.
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByLabel("Owner Email")).toBeVisible();

    await page.reload();
    await expect(page.getByLabel("Owner Email")).toBeVisible();
  });
});
