import { expect, test } from "@playwright/test";

test.describe("Ticket 14 E2E: Job Scout Onboarding, Filtering, XSS Safety, Pruning & Watches", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("rejects unauthenticated /api/v1/jobs/* with 401 RFC 9457 and exercises full Job Scout workflow", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /api/v1/jobs/* endpoints return 401 RFC 9457 Problem Details.
    const unauthResp = await request.get("/api/v1/jobs/postings");
    expect(unauthResp.status()).toBe(401);
    expect(unauthResp.headers()["content-type"]).toContain("application/problem+json");
    const problem = (await unauthResp.json()) as {
      type: string;
      title: string;
      status: number;
      detail: string;
    };
    expect(problem.status).toBe(401);
    expect(problem.title).toBeTruthy();
    expect(problem.detail).toBeTruthy();

    // 2. Owner login -> switch to Jobs tab (?tab=jobs full-canvas layout).
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await page.getByRole("button", { name: /^jobs$/i }).click();
    await expect(page).toHaveURL(/\?tab=jobs/);
    await expect(page.getByRole("heading", { name: "Set up your Job Scout" })).toBeVisible();

    // 3. 1-Click Onboarding: pick roles, city, starter AI/Tech ATS toggle -> initial scan completes.
    await page.getByRole("button", { name: "AI / ML Engineer" }).click();
    await page.getByRole("button", { name: "Backend Engineer" }).click();
    await page.getByRole("button", { name: "Ho Chi Minh City" }).click();
    await page.getByLabel(/Include curated AI\/Tech company ATS boards/i).check();
    await page.getByRole("button", { name: /start scouting/i }).click();

    // Card feed renders all 6 deterministic postings across all tracks with dedup, VND/USD salary, & tags.
    await expect(page.getByText("6 postings")).toBeVisible();
    const aiCard = page.locator("article", { hasText: "Senior AI Engineer" });
    await expect(aiCard).toBeVisible();
    await expect(aiCard).toContainText("Acme AI Vietnam");
    await expect(aiCard).toContainText("40M–60M VND/mo");
    await expect(aiCard).toContainText("AI / ML");
    await expect(aiCard).toContainText("3 boards");
    await expect(aiCard).toContainText("Also on:");
    await expect(aiCard).toContainText("LinkedIn");
    await expect(aiCard).toContainText("TopDev");

    const backendCard = page.locator("article", { hasText: "Remote Backend Engineer" });
    await expect(backendCard).toContainText("$3,000–$4,500/mo");
    await expect(backendCard).toContainText("Remote");

    const vnDataCard = page.locator("article", { hasText: "Kỹ sư Dữ liệu (Data Engineer)" });
    await expect(vnDataCard).toContainText("30M–50M VND/mo");
    await expect(vnDataCard).toContainText("Hybrid");

    // 4. Filter by status, role, work mode, salary disclosed, search query, and Clear filters.
    await page.getByRole("group", { name: "Filter by work mode" }).getByRole("button", { name: /^Remote/i }).click();
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(backendCard).toBeVisible();

    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(page.getByText("6 postings")).toBeVisible();

    await page.getByLabel("Filter by role category").selectOption("data");
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(vnDataCard).toBeVisible();

    await page.getByRole("button", { name: "Clear filters" }).click();
    await page.getByRole("button", { name: "Salary disclosed" }).click();
    await expect(page.getByText("5 postings")).toBeVisible();

    const searchInput = page.getByLabel("Filter job postings");
    await searchInput.fill("DevOps");
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(page.locator("article", { hasText: "DevOps / Cloud Engineer" })).toBeVisible();

    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(page.getByText("6 postings")).toBeVisible();

    // 5. Open JobDetailDrawer -> verify sanitized JD renders without executing XSS payload -> close cleanly.
    await aiCard.getByRole("button", { name: "Senior AI Engineer", exact: true }).click();
    const drawer = page.getByRole("dialog", { name: "Senior AI Engineer" });
    await expect(drawer).toBeVisible();
    await expect(drawer).toContainText(
      "Build production RAG agents and LLM pipelines with LangGraph.",
    );
    await expect(drawer).not.toContainText("window.__jobsXss");
    await expect(drawer).toContainText("Seen across 3 source(s)");
    const xssFlag = await page.evaluate(
      () => (window as unknown as { __jobsXss?: boolean }).__jobsXss,
    );
    expect(xssFlag).toBeUndefined();
    await drawer.getByRole("button", { name: "Close job detail" }).click();
    await expect(drawer).toHaveCount(0);

    // 6. Save Senior AI Engineer -> trigger follow-up scan where Junior QA Tester is pruned
    //    while saved Senior AI Engineer stays protected with is_expired=true.
    await aiCard.getByRole("button", { name: "Save", exact: true }).click();
    await expect(aiCard.getByRole("button", { name: "Saved", exact: true })).toBeVisible();

    const prepResp = await request.post("/api/v1/test/jobs/prepare-followup-prune");
    expect(prepResp.ok()).toBeTruthy();

    await page.getByRole("button", { name: "Scan now" }).click();
    await expect(page.getByText("4 postings")).toBeVisible();
    await expect(page.locator("article", { hasText: "Junior QA Tester" })).toHaveCount(0);

    // Saved tab hides expired postings until "Show expired" is toggled on.
    const statusTabs = page.getByRole("tablist", { name: "Posting status" });
    await statusTabs.getByRole("tab", { name: "Saved", exact: true }).click();
    await expect(page.getByText("0 postings")).toBeVisible();

    await page.getByRole("button", { name: "Show expired" }).click();
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(aiCard).toContainText("Expired");

    // Manual delete removes the protected saved posting permanently.
    await aiCard.getByRole("button", { name: "Delete Senior AI Engineer", exact: true }).click();
    await expect(page.getByText("0 postings")).toBeVisible();

    await page
      .getByRole("region", { name: "Job filters" })
      .getByRole("button", { name: "Clear filters" })
      .click();
    await expect(page.getByText("4 postings")).toBeVisible();

    // Verify Mark applied and Ignore lifecycle transitions & status tabs.
    const backendCardAfter = page.locator("article", { hasText: "Remote Backend Engineer" });
    await backendCardAfter.getByRole("button", { name: "Mark applied", exact: true }).click();
    await expect(backendCardAfter.getByRole("button", { name: "Applied", exact: true })).toBeVisible();
    await statusTabs.getByRole("tab", { name: "Applied", exact: true }).click();
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(backendCardAfter).toBeVisible();

    await statusTabs.getByRole("tab", { name: "All", exact: true }).click();
    await expect(page.getByText("4 postings")).toBeVisible();
    const devopsCard = page.locator("article", { hasText: "DevOps / Cloud Engineer" });
    await devopsCard.getByRole("button", { name: "Ignore DevOps / Cloud Engineer", exact: true }).click();
    await statusTabs.getByRole("tab", { name: "Ignored", exact: true }).click();
    await expect(page.getByText("1 posting")).toBeVisible();
    await expect(devopsCard).toBeVisible();

    await page
      .getByRole("region", { name: "Job filters" })
      .getByRole("button", { name: "Clear filters" })
      .click();
    await expect(page.getByText("4 postings")).toBeVisible();

    // 7. Job Watches modal: SSRF rejection shows inline alert -> create/toggle/delete custom watch.
    await page.getByRole("button", { name: "Watches" }).click();
    const watchesDialog = page.getByRole("dialog", { name: "Job Watches" });
    await expect(watchesDialog).toBeVisible();

    await watchesDialog.locator("#watch-name-input").fill("SSRF Probe Watch");
    await watchesDialog.locator("#watch-keywords-input").fill("AI Engineer");
    await watchesDialog.locator("#watch-ats-urls-input").fill("http://127.0.0.1/board");
    await watchesDialog.getByRole("button", { name: "Add Watch" }).click();
    await expect(watchesDialog.getByRole("alert")).toContainText(/safety policy|rejected/i);

    // Create valid custom watch -> toggle Enabled/Paused -> delete custom watch cleanly.
    await watchesDialog.locator("#watch-name-input").fill("Custom Vietnam Backend");
    await watchesDialog.locator("#watch-keywords-input").fill("Backend Engineer, Go");
    await watchesDialog.locator("#watch-ats-urls-input").fill("https://boards.greenhouse.io/vercel");
    await watchesDialog.getByRole("button", { name: "Add Watch" }).click();

    const customWatchRow = watchesDialog.locator("li", { hasText: "Custom Vietnam Backend" });
    await expect(customWatchRow).toBeVisible();

    const toggleSwitch = customWatchRow.getByRole("switch", {
      name: "Toggle Custom Vietnam Backend",
    });
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "true");
    await toggleSwitch.click();
    await expect(toggleSwitch).toHaveAttribute("aria-checked", "false");

    await customWatchRow.getByRole("button", { name: "Delete Custom Vietnam Backend" }).click();
    await expect(customWatchRow).toHaveCount(0);

    await watchesDialog.getByRole("button", { name: "Close job watches" }).click();
    await expect(watchesDialog).toHaveCount(0);
  });
});
