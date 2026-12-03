import { expect, test } from "@playwright/test";

test.describe("Ticket 03: Article Reader Progressive Disclosure & Daily Brief Filtering", () => {
  let todayIso = "";
  let yesterdayIso = "";

  test.beforeEach(async ({ request }) => {
    const seedResp = await request.post("/api/v1/test/seed-ticket-03");
    expect(seedResp.ok()).toBeTruthy();
    const body = (await seedResp.json()) as { today: string; yesterday: string };
    todayIso = body.today;
    yesterdayIso = body.yesterday;
  });

  test("switches Daily Brief dates, filters by category/source/tag/search shortcut, and expands XSS-safe full content on demand", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();

    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();

    // Date switcher displays owner timezone and per-day counts
    const datesGroup = page.getByRole("group", { name: "Daily Brief dates" });
    await expect(datesGroup.getByRole("button", { name: new RegExp(`${todayIso}.*2`) })).toBeVisible();
    await expect(
      datesGroup.getByRole("button", { name: new RegExp(`${yesterdayIso}.*1`) }),
    ).toBeVisible();

    // Switch to yesterday's Daily Brief
    await datesGroup.getByRole("button", { name: new RegExp(yesterdayIso) }).click();
    await expect(page.getByText("Sparse Attention Kernel Benchmarks")).toBeVisible();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toHaveCount(0);

    // Switch to today's Daily Brief
    await datesGroup.getByRole("button", { name: new RegExp(todayIso) }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();

    // Filter by Category pill
    await page.getByRole("button", { name: "Engineering Blogs" }).click();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toHaveCount(0);
    await page.getByRole("button", { name: "All" }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();

    // Filter by specific Source dropdown
    const sourceSelect = page.getByLabel("Filter by source");
    const openAiValue = await sourceSelect
      .locator("option", { hasText: "OpenAI News" })
      .getAttribute("value");
    expect(openAiValue).toBeTruthy();
    await sourceSelect.selectOption(openAiValue!);
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toHaveCount(0);
    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();

    // Filter by Tag dropdown
    await page.getByLabel("Filter by tag").selectOption("evals");
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toHaveCount(0);
    await page.getByRole("button", { name: "Clear filters" }).click();

    // Focus keyword search via `/` shortcut and test empty filtered state + reset
    await page.keyboard.press("/");
    const searchInput = page.getByLabel("Search articles");
    await expect(searchInput).toBeFocused();
    await searchInput.fill("Adaptive");
    await searchInput.press("Enter");
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toHaveCount(0);

    await searchInput.fill("definitely-not-present");
    await searchInput.press("Enter");
    await expect(page.getByText("No matching articles")).toBeVisible();
    await page.getByRole("button", { name: "Reset filters" }).click();
    await expect(page.getByText("Adaptive Compute Reasoning Release")).toBeVisible();
    await expect(page.getByText("Deterministic Agent Evals Guide")).toBeVisible();

    // Open Focused Article Reader & inspect progressive disclosure
    await page.getByRole("button", { name: /Adaptive Compute Reasoning Release/i }).click();
    const reader = page.getByLabel("Article Reader");
    await expect(reader.getByText("Signal Heat: 2 sources")).toBeVisible();
    await expect(reader.getByText("Key takeaways")).toBeVisible();

    const expandButton = reader.getByRole("button", { name: "Show full extracted content" });
    await expect(expandButton).toHaveAttribute("aria-expanded", "false");

    await expandButton.click();
    await expect(
      reader.getByRole("button", { name: "Hide full extracted content" }),
    ).toHaveAttribute("aria-expanded", "true");
    await expect(
      reader.getByText(
        "Full extracted technical analysis of adaptive compute kernels across long-context coding benchmarks.",
      ),
    ).toBeVisible();
    await expect(reader.getByText("Second verified paragraph with 2 < 3 math notation.")).toBeVisible();

    // XSS payload from raw_content was stripped and never executed
    const xssTriggered = await page.evaluate(
      () => (window as unknown as { __xssTriggered?: boolean }).__xssTriggered,
    );
    expect(xssTriggered).toBeUndefined();

    // Signal Heat sibling attribution link is safely rendered
    const siblingLink = reader.getByRole("link", { name: "Ars Technica AI" });
    await expect(siblingLink).toHaveAttribute(
      "href",
      "https://arstechnica.com/ai/adaptive-reasoning",
    );
    await expect(siblingLink).toHaveAttribute("rel", "noopener noreferrer");

    // Selecting another article resets progressive disclosure back to collapsed
    await page.getByRole("button", { name: /Deterministic Agent Evals Guide/i }).click();
    await expect(
      reader.getByRole("button", { name: "Show full extracted content" }),
    ).toHaveAttribute("aria-expanded", "false");
  });
});
