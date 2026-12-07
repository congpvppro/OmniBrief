import { expect, test } from "@playwright/test";

test.describe("Ticket 13 E2E: Keyboard Triage Shortcuts, Focus Guards, Active-Tray Search & Reset", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("completes keyboard triage (j/k/Arrows, e Done/Undo, o Gmail, Escape), strict input/select/dialog focus guards, and active-tray search + topic + Reset filters", async ({
    page,
    request,
  }) => {
    // Spy on window.open so `o` shortcut is verified without launching external browser popups.
    await page.addInitScript(() => {
      (window as unknown as { __openedUrls: Array<{ url: string; target?: string; features?: string }> }).__openedUrls = [];
      window.open = ((url?: string | URL, target?: string, features?: string) => {
        (window as unknown as { __openedUrls: Array<{ url: string; target?: string; features?: string }> }).__openedUrls.push({
          url: String(url ?? ""),
          target,
          features,
        });
        return null;
      }) as typeof window.open;
    });

    const seedResp = await request.post("/api/v1/test/email/seed-tray-board");
    expect(seedResp.ok()).toBeTruthy();

    await page.goto("/?tab=emails");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Emails" })).toBeVisible();
    await expect(page.getByTestId("email-keyboard-hints")).toBeVisible();

    const trayNav = page.getByRole("tablist", { name: /email trays/i });
    const topicGroup = page.getByRole("group", { name: /topic filters/i });
    const reader = page.getByRole("complementary", { name: /email reader/i });
    const rows = page.locator("button[data-email-row]");

    // 1. Switch to Needs Reply and step with ArrowDown / j / k / ArrowUp (marking each read).
    await trayNav.getByRole("tab", { name: /needs reply/i }).click();
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0).getByLabel("Unread")).toBeVisible();
    await expect(rows.nth(1).getByLabel("Unread")).toBeVisible();

    await page.keyboard.press("ArrowDown");
    await expect(reader).toContainText("Staff Engineer Interview Loop");
    await expect(rows.nth(0).getByLabel("Unread")).toHaveCount(0);

    await page.keyboard.press("j");
    await expect(reader).toContainText("Thesis Checkpoint Deadline");
    await expect(rows.nth(1).getByLabel("Unread")).toHaveCount(0);

    await page.keyboard.press("k");
    await expect(reader).toContainText("Staff Engineer Interview Loop");

    await page.keyboard.press("j");
    await expect(reader).toContainText("Thesis Checkpoint Deadline");
    await page.keyboard.press("ArrowUp");
    await expect(reader).toContainText("Staff Engineer Interview Loop");

    // 2. Press `o` to open selected thread in Gmail with safe window.open flags.
    await page.keyboard.press("o");
    const opened = await page.evaluate(
      () => (window as unknown as { __openedUrls: Array<{ url: string; target?: string; features?: string }> }).__openedUrls,
    );
    expect(opened).toEqual([
      {
        url: "https://mail.google.com/mail/u/0/#inbox/e2e-tb-th-1",
        target: "_blank",
        features: "noopener,noreferrer",
      },
    ]);

    // 3. Focus guard inside Search input: typing j, e, o, ArrowDown must NOT trigger shortcuts.
    const searchInput = page.getByLabel("Search emails");
    await searchInput.click();
    await searchInput.type("jeo");
    await page.keyboard.press("ArrowDown");

    const openedAfterTyping = await page.evaluate(
      () => (window as unknown as { __openedUrls: Array<{ url: string }> }).__openedUrls,
    );
    expect(openedAfterTyping).toHaveLength(1);
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");
    await expect(reader).toContainText("Staff Engineer Interview Loop");

    // Escape inside search input clears & blurs search while leaving Reader Pane open.
    await page.keyboard.press("Escape");
    await expect(searchInput).toHaveValue("");
    await expect(searchInput).not.toBeFocused();
    await expect(reader).toContainText("Staff Engineer Interview Loop");

    // 4. Focus guard inside Move to Tray <select> and Disconnect modal [role="dialog"].
    const moveSelect = reader.getByLabel(/move to tray/i);
    await moveSelect.focus();
    await page.keyboard.press("o");
    await page.keyboard.press("e");
    expect(
      await page.evaluate(
        () => (window as unknown as { __openedUrls: Array<{ url: string }> }).__openedUrls,
      ),
    ).toHaveLength(1);
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");

    await page.getByRole("button", { name: /disconnect gmail/i }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("o");
    await page.keyboard.press("e");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(reader).toContainText("Staff Engineer Interview Loop");

    // 5. Escape outside inputs/modals closes Reader Pane.
    await page.keyboard.press("Escape");
    await expect(reader).toContainText("Nothing selected");

    // 6. Select with j, press e to mark Done -> switch to Done tab -> j + e to Undo.
    await page.keyboard.press("j");
    await expect(reader).toContainText("Staff Engineer Interview Loop");
    await page.keyboard.press("e");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("1");
    await expect(trayNav.getByRole("tab", { name: /needs reply/i })).toContainText("2");

    await trayNav.getByRole("tab", { name: /done/i }).click();
    await expect(rows).toHaveCount(1);
    await page.keyboard.press("j");
    await expect(reader.getByRole("button", { name: /^undo$/i })).toBeVisible();
    await page.keyboard.press("e");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");
    await expect(trayNav.getByRole("tab", { name: /needs reply/i })).toContainText("3");

    // 7. Active-tray search + Topic chip combination + Reset filters empty state.
    await trayNav.getByRole("tab", { name: /needs reply/i }).click();
    await topicGroup.getByRole("button", { name: "School" }).click();
    await searchInput.fill("Checkpoint");
    await searchInput.press("Enter");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("Thesis Checkpoint Deadline");

    // Search term belonging to Updates tray yields empty filtered state with Reset filters.
    await searchInput.fill("Monthly Bank Statement");
    await searchInput.press("Enter");
    await expect(page.getByRole("heading", { name: "No matching emails" })).toBeVisible();
    await page.getByRole("button", { name: "Reset filters" }).click();

    await expect(searchInput).toHaveValue("");
    await expect(rows).toHaveCount(6);
  });
});
