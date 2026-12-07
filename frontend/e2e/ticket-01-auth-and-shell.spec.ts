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

    // Emails tab is enabled in Phase 2 while Jobs & Assistant remain disabled.
    await expect(page.getByRole("button", { name: /emails/i })).toBeEnabled();
    for (const label of ["Jobs", "Assistant"]) {
      await expect(page.getByRole("button", { name: new RegExp(label, "i") })).toBeDisabled();
    }

    // Session & Light/Dark preference survive a real browser reload.
    await page.getByRole("button", { name: "Switch to light theme" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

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
