import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchJobPostings, fetchJobsBoards, fetchLatestJobsSync } from "../api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Jobs API runtime boundary validation", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("rejects malformed board definitions, role presets, and ATS presets in /boards", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          boards: [
            {
              id: "linkedin",
              name: "LinkedIn",
              track: "invalid_track",
              region: "Global",
              is_available: true,
              enabled_by_default: true,
              description: "Jobs",
            },
          ],
          role_presets: [],
          ats_presets: [],
        }),
      ),
    );
    await expect(fetchJobsBoards()).rejects.toThrow(/Invalid/i);

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          boards: [],
          role_presets: [{ id: "not_a_role", label: "Bogus", keywords: ["x"] }],
          ats_presets: [],
        }),
      ),
    );
    await expect(fetchJobsBoards()).rejects.toThrow(/Invalid/i);

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          boards: [],
          role_presets: [],
          ats_presets: [
            {
              id: "acme",
              company: "Acme",
              provider: "unknown_ats",
              ats_url: "https://example.com",
            },
          ],
        }),
      ),
    );
    await expect(fetchJobsBoards()).rejects.toThrow(/Invalid/i);
  });

  it("rejects invalid trigger_type or status enum values in JobSyncRun", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          run: {
            id: "run-1",
            trigger_type: "unexpected_trigger",
            status: "completed",
            started_at: "2026-12-07T06:00:00Z",
          },
        }),
      ),
    );
    await expect(fetchLatestJobsSync()).rejects.toThrow(/Invalid JobSyncRun/i);

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          run: {
            id: "run-2",
            trigger_type: "manual",
            status: "bogus_status",
            started_at: "2026-12-07T06:00:00Z",
          },
        }),
      ),
    );
    await expect(fetchLatestJobsSync()).rejects.toThrow(/Invalid JobSyncRun/i);
  });

  it("rejects invalid enum values on JobPosting payloads", async () => {
    const basePosting = {
      id: "job-1",
      title: "AI Engineer",
      company: "Acme",
      apply_url: "https://example.com/job/1",
      role_category: "ai_ml",
      work_mode: "remote",
      seniority: "senior",
      employment_type: "full_time",
      salary_interval: "monthly",
      status: "new",
    };

    for (const [field, badValue] of [
      ["role_category", "invalid_role"],
      ["work_mode", "teleport"],
      ["seniority", "emperor"],
      ["employment_type", "volunteer"],
      ["salary_interval", "decade"],
      ["status", "archived_forever"],
    ] as const) {
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValueOnce(
          jsonResponse({
            postings: [{ ...basePosting, [field]: badValue }],
            total: 1,
            limit: 24,
            offset: 0,
          }),
        ),
      );
      await expect(fetchJobPostings({})).rejects.toThrow(/Invalid JobPosting/i);
    }
  });

  it("accepts workable as a valid StarterAtsPreset provider", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(
        jsonResponse({
          boards: [],
          role_presets: [],
          ats_presets: [
            {
              id: "huggingface",
              company: "Hugging Face",
              provider: "workable",
              ats_url: "https://apply.workable.com/huggingface",
            },
          ],
        }),
      ),
    );
    const meta = await fetchJobsBoards();
    expect(meta.ats_presets).toEqual([
      {
        id: "huggingface",
        company: "Hugging Face",
        provider: "workable",
        ats_url: "https://apply.workable.com/huggingface",
      },
    ]);
  });
});
