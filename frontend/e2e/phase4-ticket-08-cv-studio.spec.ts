import { expect, test } from "@playwright/test";

const SCREENSHOT_DIR =
  "C:/Users/Dell/.gemini/antigravity/brain/d8d964b9-38af-4cb7-9424-e4e2c1ee3249/scratch/screenshots";

function buildMinimalPdfBuffer(text: string): Buffer {
  const escaped = text.replace(/\\/g, "\\\\").replace(/\(/g, "\\(").replace(/\)/g, "\\)");
  const stream = Buffer.from(`BT /F1 12 Tf 72 720 Td (${escaped}) Tj ET`, "latin1");
  const objs = [
    Buffer.from("1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n", "ascii"),
    Buffer.from("2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n", "ascii"),
    Buffer.from(
      "3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
      "ascii",
    ),
    Buffer.from("4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n", "ascii"),
    Buffer.concat([
      Buffer.from(`5 0 obj\n<< /Length ${stream.length} >>\nstream\n`, "ascii"),
      stream,
      Buffer.from("\nendstream\nendobj\n", "ascii"),
    ]),
  ];

  const chunks: Buffer[] = [Buffer.from("%PDF-1.4\n", "ascii")];
  let offset = chunks[0].length;
  const offsets: number[] = [0];
  for (const obj of objs) {
    offsets.push(offset);
    chunks.push(obj);
    offset += obj.length;
  }
  const xrefPos = offset;
  let xref = `xref\n0 ${offsets.length}\n0000000000 65535 f \n`;
  for (const off of offsets.slice(1)) {
    xref += `${String(off).padStart(10, "0")} 00000 n \n`;
  }
  xref += `trailer\n<< /Size ${offsets.length} /Root 1 0 R >>\nstartxref\n${xrefPos}\n%%EOF\n`;
  chunks.push(Buffer.from(xref, "ascii"));
  return Buffer.concat(chunks);
}

async function sendAssistantPrompt(page: import("@playwright/test").Page, text: string) {
  const composer = page.getByLabel("Ask OmniBrief Assistant");
  await composer.fill(text);
  await page.getByRole("button", { name: "Send message" }).click();
}

test.describe("Phase 4 Ticket 8 E2E: Master CV (PDF/Markdown), CV Match & Tailored CV Diffs", () => {
  test.beforeEach(async ({ request }) => {
    const resetResp = await request.post("/api/v1/test/reset");
    expect(resetResp.ok()).toBeTruthy();
  });

  test("uploads Master CV PDF, edits Markdown, runs CV Match & Tailored CV while Master CV stays untouched", async ({
    page,
    request,
  }) => {
    // 1. Unauthenticated /api/v1/cv/master must fail with RFC 9457 401.
    const unauthResp = await request.get("/api/v1/cv/master");
    expect(unauthResp.status()).toBe(401);
    expect(unauthResp.headers()["content-type"]).toContain("application/problem+json");
    const unauthJson = await unauthResp.json();
    expect(unauthJson.code).toBe("AUTH_REQUIRED");

    // 2. Authenticate as Owner and seed Job Postings.
    await page.goto("/");
    await page.getByLabel("Owner Email").fill("owner@omnibrief.local");
    await page.getByLabel("Password").fill("correct-horse-battery-staple");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "Daily Brief" })).toBeVisible();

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

    // 3. Navigate to Assistant -> CV Studio & upload a PDF resume.
    await page.getByRole("button", { name: /assistant/i }).click();
    await expect(page.getByRole("heading", { name: "OmniBrief Assistant" })).toBeVisible();

    await page.getByRole("tab", { name: /cv studio/i }).click();
    await expect(page.getByTestId("cv-studio-panel")).toBeVisible();
    await expect(page.getByText("Read-only for Assistant")).toBeVisible();

    const pdfInput = page.getByLabel("Upload Master CV PDF");
    await pdfInput.setInputFiles({
      name: "owner-master-cv.pdf",
      mimeType: "application/pdf",
      buffer: buildMinimalPdfBuffer(
        "Senior AI Engineer: Python, LangGraph, RAG pipelines, FastAPI, PostgreSQL",
      ),
    });
    await expect(page.getByTestId("master-cv-meta")).toContainText("pdf");
    await expect(page.getByTestId("master-cv-meta")).toContainText("owner-master-cv.pdf");
    await expect(page.getByLabel("Master CV Content")).toContainText("LangGraph");

    const savedMasterContent =
      "# Nguyen Van A - Master CV\n- Built production LangGraph RAG pipelines with Python & PostgreSQL.\n- Designed FastAPI services.";
    await page.getByLabel("Master CV Content").fill(savedMasterContent);
    await page.getByRole("button", { name: "Save Master CV" }).click();
    await expect(page.getByRole("status")).toContainText("Master CV saved");
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/04-cv-master-upload.png`,
      fullPage: true,
    });

    // 4. Switch to Chat and ask Assistant to run CV Match.
    await page.getByRole("tab", { name: /^chat$/i }).click();
    await sendAssistantPrompt(page, "Đánh giá CV Match của tôi với job Senior AI Engineer");
    const matchReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(matchReply).toContainText("tool: analyze_cv_match");
    await expect(matchReply).toContainText("CV Match");
    const evidencePanel = page.getByTestId("assistant-evidence-panel");
    await expect(evidencePanel).toContainText(/\[\d+\] CV/);
    await expect(evidencePanel).toContainText("cv:master");
    await expect(evidencePanel).toContainText("Open CV Studio");
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/05-assistant-cv-match.png`,
      fullPage: true,
    });

    // 5. Ask Assistant to tailor CV for Senior AI Engineer & inspect diff preview in CV Studio.
    await page.getByRole("button", { name: "New chat" }).click();
    await sendAssistantPrompt(page, "Hãy tạo Tailored CV cho job Senior AI Engineer");
    const tailorReply = page.locator('[data-testid="chat-message-assistant"]').last();
    await expect(tailorReply).toContainText("tool: tailor_cv_for_job");
    await expect(evidencePanel).toContainText("Open CV Studio");

    await evidencePanel.getByRole("button", { name: "Open CV Studio" }).first().click();
    await expect(page.getByTestId("cv-studio-panel")).toBeVisible();
    await expect(page.getByTestId("tailored-cv-match-summary")).toContainText("Senior AI Engineer");
    await expect(page.getByTestId("tailored-cv-diffs")).toContainText("grounded: master_cv");
    await expect(page.getByTestId("tailored-cv-markdown-preview")).toContainText("LangGraph");
    // Verify Master CV itself remained completely unchanged!
    await expect(page.getByLabel("Master CV Content")).toHaveValue(savedMasterContent);
    await page.screenshot({
      path: `${SCREENSHOT_DIR}/06-cv-tailored-diff.png`,
      fullPage: true,
    });
  });
});

