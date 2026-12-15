import { expect, test } from "@playwright/test";

const SCREENSHOT_DIR =
  "C:/Users/Dell/.gemini/antigravity/brain/d8d964b9-38af-4cb7-9424-e4e2c1ee3249/scratch/screenshots";

async function sendAssistantPrompt(page: import("@playwright/test").Page, text: string) {
  const composer = page.getByLabel("Ask OmniBrief Assistant");
  await composer.fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
}

test.describe("Phase 4 Tickets 4-7 E2E: Interactive Assistant, CRAG Tavily Fallback & Wave 1 Tools", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("enforces 401 auth on chat endpoints, streams citations, runs CRAG web fallback & bookmarks jobs", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /api/v1/chat/sessions must fail with RFC 9457 401.
    const unauthResp = await request.get("/api/v1/chat/sessions");
    expect(unauthResp.status()).toBe(401);
    expect(unauthResp.headers()["content-type"]).toContain("application/problem+json");
    const unauthJson = await unauthResp.json();
    expect(unauthJson.code).toBe("AUTH_REQUIRED");

    // 2. Authenticate as Owner via UI login form.
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

    // 3. Seed deterministic News articles, Job postings, and Emails for the authenticated Owner.
    const newsSync = await page.request.post("/api/v1/news/sync");
    expect(newsSync.ok()).toBeTruthy();

    const jobsOnboard = await page.request.post("/api/v1/jobs/watches/onboarding", {
      data: {
        roles: ["ai_ml"],
        work_modes: ["remote", "hybrid"],
        cities: ["Ho Chi Minh City"],
        include_starter_ats: false,
        background: false,
      },
    });
    expect(jobsOnboard.ok()).toBeTruthy();

    const emailSeed = await page.request.post("/api/v1/test/email/seed-pending-triage");
    expect(emailSeed.ok()).toBeTruthy();

    // 4. Open the Phase 4 Assistant tab (?tab=assistant).
    await page.getByRole("button", { name: /assistant/i }).click();
    await expect(page).toHaveURL(/\?tab=assistant/);
    await expect(page.getByRole("heading", { name: "OmniBrief Assistant" })).toBeVisible();

    // 5. Ambiguous query triggers clarification_node instead of hallucinating.
    await sendAssistantPrompt(page, "giúp tôi");
    await expect(
      page.locator('[data-testid="chat-message-assistant"]').last(),
    ).toContainText(/AI News/i);

    // 6. AI News query calls search_ai_news, cites [1], opens Evidence panel, and jumps to Daily Brief.
    await page.getByRole("button", { name: "New chat" }).click();
    await sendAssistantPrompt(page, "Tóm tắt tin AI OpenAI hôm nay");
    const newsReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(newsReply).toContainText("tool: search_ai_news");
    const evidencePanel = page.getByTestId("assistant-evidence-panel");
    await expect(evidencePanel).toContainText("[1] News");
    await expect(evidencePanel.getByRole("button", { name: /open daily brief/i }).first()).toBeVisible();
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/01-assistant-news-evidence.png`,
      fullPage: true,
    });

    await evidencePanel.getByRole("button", { name: /open daily brief/i }).first().click();
    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await page.getByRole("button", { name: /assistant/i }).click();

    // 7. Public out-of-DB topic triggers CRAG rag_empty -> query_rewrite -> tavily_fallback Web citation.
    await page.getByRole("button", { name: "New chat" }).click();
    await sendAssistantPrompt(page, "Anthropic MCP là gì?");
    const webReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(webReply).toContainText(/Model Context Protocol|Tavily fallback/i);
    await expect(evidencePanel).toContainText("[1] Web");
    await expect(evidencePanel).toContainText("Anthropic Model Context Protocol");
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/02-assistant-tavily-fallback.png`,
      fullPage: true,
    });

    // 8. Private Email missing data must report missing evidence and NEVER call Tavily web fallback.
    await page.getByRole("button", { name: "New chat" }).click();
    await sendAssistantPrompt(page, "Tìm email hóa đơn điện tháng 12");
    const emailMissingReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(emailMissingReply).toContainText("Thiếu dữ liệu");
    await expect(evidencePanel).not.toContainText("[1] Web");

    // 9. Job bookmarking executes search_jobs + bookmark_job and updates Jobs tab to Saved.
    await page.getByRole("button", { name: "New chat" }).click();
    await sendAssistantPrompt(page, "Bookmark job AI phù hợp nhất giúp tôi");
    const jobReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(jobReply).toContainText("tool: bookmark_job");
    await expect(jobReply).toContainText("Saved");
    await expect(evidencePanel).toContainText("[1] Jobs");
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/03-assistant-bookmark-job.png`,
      fullPage: true,
    });

    await evidencePanel.getByRole("button", { name: /open jobs/i }).first().click();
    await expect(page.getByRole("heading", { name: /jobs/i })).toBeVisible();
    await expect(page.getByRole("button", { name: "Saved" }).first()).toBeVisible();

    // 10. Reloading keeps persisted Assistant session history intact.
    await page.getByRole("button", { name: /assistant/i }).click();
    await page.reload();
    await expect(page).toHaveURL(/\?tab=assistant/);
    await expect(page.locator('[data-testid="chat-message-assistant"]').first()).toContainText(
      /Saved|bookmark/i,
    );
  });
});
