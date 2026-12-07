import { expect, test } from "@playwright/test";

test.describe("Ticket 12 E2E: Tray Board, Topic Filters, Corrections, Handled & Keyboard Triage", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("enforces auth 401 and completes Tray tabs, Topic filters, urgency ordering, is_read, Move to Tray, Mark all done + Undo, and keyboard shortcuts", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /read, /feedback, and /mark-all-handled return 401 RFC 9457.
    for (const [path, body] of [
      ["/api/v1/email/emails/00000000-0000-0000-0000-000000000001/read", { is_read: true }],
      [
        "/api/v1/email/emails/00000000-0000-0000-0000-000000000001/feedback",
        { kind: "handled", value: null },
      ],
      ["/api/v1/email/trays/needs_reply/mark-all-handled", null],
    ] as const) {
      const resp = await request.post(path, body ? { data: body } : undefined);
      expect(resp.status()).toBe(401);
      const json = await resp.json();
      expect(json.code).toBe("AUTH_REQUIRED");
    }

    // 2. Seed multi-tray, multi-topic classified emails & sign in to Emails tab.
    const seedResp = await request.post("/api/v1/test/email/seed-tray-board");
    expect(seedResp.ok()).toBeTruthy();

    await page.goto("/?tab=emails");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Emails" })).toBeVisible();

    const trayNav = page.getByRole("tablist", { name: /email trays/i });
    await expect(trayNav.getByRole("tab", { name: /needs reply/i })).toContainText("3");
    await expect(trayNav.getByRole("tab", { name: /updates/i })).toContainText("1");
    await expect(trayNav.getByRole("tab", { name: /promotional/i })).toContainText("1");
    await expect(trayNav.getByRole("tab", { name: /sales/i })).toContainText("1");
    await expect(trayNav.getByRole("tab", { name: /spam/i })).toContainText("0");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");

    // 3. Switch to Needs Reply -> urgency >= 4 items pinned first above newer urgency=2 item.
    await trayNav.getByRole("tab", { name: /needs reply/i }).click();
    const rows = page.locator("button[data-email-row]");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0)).toContainText("Staff Engineer Interview Loop");
    await expect(rows.nth(1)).toContainText("Thesis Checkpoint Deadline");
    await expect(rows.nth(2)).toContainText("Quick Coffee Sync Follow-up");
    await expect(page.getByTestId("urgent-dot")).toHaveCount(2);

    // 4. Open second email -> triggers POST /read, displays Reader metadata (top-2 probs, low_confidence, Human).
    await expect(rows.nth(1).getByLabel("Unread")).toBeVisible();
    await rows.nth(1).click();
    await expect(rows.nth(1).getByLabel("Unread")).toHaveCount(0);

    const reader = page.getByRole("complementary", { name: /email reader/i });
    await expect(reader).toContainText("needs_reply 52%");
    await expect(reader).toContainText("updates 42%");
    await expect(reader).toContainText("Low confidence");
    await expect(reader).toContainText("Human");
    await expect(reader.getByRole("link", { name: /open in gmail/i })).toHaveAttribute(
      "href",
      "https://mail.google.com/mail/u/0/#inbox/e2e-tb-th-2",
    );

    // 5. Move to Tray correction updates effective tray + agreement % (5/6 = 83%) and persists across reload.
    await reader.getByLabel(/move to tray/i).selectOption("updates");
    await expect(page.getByTestId("email-triage-footer")).toContainText("Agreement: 83%");
    await expect(trayNav.getByRole("tab", { name: /needs reply/i })).toContainText("2");
    await expect(trayNav.getByRole("tab", { name: /updates/i })).toContainText("2");

    await page.reload();
    await expect(trayNav.getByRole("tab", { name: /needs reply/i })).toContainText("2");
    await expect(trayNav.getByRole("tab", { name: /updates/i })).toContainText("2");
    await expect(page.getByTestId("email-triage-footer")).toContainText("Agreement: 83%");

    // 6. Topic filter chips filter across active items.
    const topicGroup = page.getByRole("group", { name: /topic filters/i });
    await topicGroup.getByRole("button", { name: "School" }).click();
    await expect(page.locator("button[data-email-row]")).toHaveCount(1);
    await expect(page.locator("button[data-email-row]").first()).toContainText(
      "Thesis Checkpoint Deadline",
    );
    await topicGroup.getByRole("button", { name: "All" }).click();

    // 7. Mark all done on Updates -> Undo toast restores both items.
    await trayNav.getByRole("tab", { name: /updates/i }).click();
    await page.getByRole("button", { name: /mark all done/i }).click();
    const toast = page.getByTestId("email-undo-toast");
    await expect(toast).toContainText(/marked 2 emails/i);
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("2");

    await toast.getByRole("button", { name: /undo/i }).click();
    await expect(trayNav.getByRole("tab", { name: /updates/i })).toContainText("2");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("0");

    // 8. Keyboard triage shortcuts: j selects first row, e marks Done, Done tab shows Undo, Escape closes Reader.
    await page.keyboard.press("j");
    await expect(reader).toContainText("Monthly Bank Statement");
    await page.keyboard.press("e");
    await expect(trayNav.getByRole("tab", { name: /done/i })).toContainText("1");

    await trayNav.getByRole("tab", { name: /done/i }).click();
    await page.locator("button[data-email-row]").first().click();
    await expect(reader.getByRole("button", { name: /^undo$/i })).toBeVisible();
    await page.keyboard.press("Escape");
  });
});
