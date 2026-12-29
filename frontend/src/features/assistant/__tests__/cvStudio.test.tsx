import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AssistantWorkspace } from "../AssistantWorkspace";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("AssistantWorkspace CV Studio", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("uploads PDF, saves Master CV Markdown, and inspects Tailored CV diffs", async () => {
    const user = userEvent.setup();
    let masterRecord = {
      id: "cv-1",
      title: "Master CV 2026",
      content_markdown: "# Summary\nBuilt Python LangGraph agents.",
      source_format: "markdown",
      source_filename: null as string | null,
      content_hash: "1122334455aabbcc",
      created_at: "2026-12-15T09:00:00Z",
      updated_at: "2026-12-15T09:00:00Z",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/v1/chat/sessions" && method === "GET") {
        return jsonResponse({ sessions: [] });
      }
      if (url === "/api/v1/cv/master" && method === "GET") {
        return jsonResponse({ master_cv: masterRecord });
      }
      if (url === "/api/v1/cv/tailored" && method === "GET") {
        return jsonResponse({
          items: [
            {
              id: "tcv-1",
              job_posting_id: "job-1",
              master_cv_id: "cv-1",
              master_cv_hash: "1122334455aabbcc",
              job_title: "Senior AI Engineer",
              company: "Acme AI Vietnam",
              tailored_markdown: "# Tailored CV\n- Built Python LangGraph agents.",
              diffs: [
                {
                  section: "Targeted Role Summary",
                  change_type: "emphasized",
                  before: "Original Master CV opening",
                  after: "Highlighted Python & LangGraph alignment",
                  rationale: "Prioritized verified JD skills.",
                  grounded_in: "master_cv",
                },
              ],
              match_summary: {
                overall_score: 88,
                matched_requirements: [
                  {
                    requirement: "LangGraph",
                    cv_evidence: "Built Python LangGraph agents.",
                    match_strength: "strong",
                  },
                ],
                gaps: [
                  {
                    requirement: "Kubernetes",
                    reason: "Not evidenced in Master CV.",
                    suggestion: "Confirm cluster ops experience if applicable.",
                  },
                ],
              },
              confirmed_facts: [],
              created_at: "2026-12-15T09:05:00Z",
              updated_at: "2026-12-15T09:05:00Z",
            },
          ],
        });
      }
      if (url === "/api/v1/cv/master/upload-pdf" && method === "POST") {
        masterRecord = {
          ...masterRecord,
          title: "PDF Resume",
          content_markdown: "Extracted Python & pgvector PDF text.",
          source_format: "pdf",
          source_filename: "resume.pdf",
          content_hash: "ffeedd0011223344",
        };
        return jsonResponse(masterRecord);
      }
      if (url === "/api/v1/cv/master" && method === "PUT") {
        masterRecord = {
          ...masterRecord,
          content_markdown: "Updated Markdown CV content",
          source_format: "markdown",
          content_hash: "9988776655443322",
        };
        return jsonResponse(masterRecord);
      }

      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AssistantWorkspace onNavigateTab={vi.fn()} />);

    await user.click(screen.getByRole("tab", { name: /cv studio/i }));

    expect(await screen.findByText("Read-only for Assistant")).toBeInTheDocument();
    expect(await screen.findByText("Match Score: 88%")).toBeInTheDocument();
    expect(screen.getByText("Targeted Role Summary")).toBeInTheDocument();
    expect(screen.getByText("grounded: master_cv")).toBeInTheDocument();

    const fileInput = screen.getByLabelText("Upload Master CV PDF");
    const pdfFile = new File(["%PDF-1.4 dummy"], "resume.pdf", { type: "application/pdf" });
    await user.upload(fileInput, pdfFile);

    await waitFor(() => {
      expect(screen.getByTestId("master-cv-meta")).toHaveTextContent("pdf");
      expect(screen.getByTestId("master-cv-meta")).toHaveTextContent("resume.pdf");
    });

    const contentArea = screen.getByLabelText("Master CV Content");
    await user.clear(contentArea);
    await user.type(contentArea, "Updated Markdown CV content");
    await user.click(screen.getByRole("button", { name: "Save Master CV" }));

    expect(await screen.findByText(/Master CV saved/i)).toBeInTheDocument();
  });
});

