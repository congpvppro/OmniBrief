import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

const BOARDS_PAYLOAD = {
  boards: [
    {
      id: "linkedin",
      name: "LinkedIn Jobs",
      track: "jobspy",
      region: "Vietnam & Global Remote",
      is_available: true,
      enabled_by_default: true,
      description: "Global and Vietnam engineering roles via JobSpy.",
    },
    {
      id: "indeed",
      name: "Indeed",
      track: "jobspy",
      region: "Vietnam & Global Remote",
      is_available: true,
      enabled_by_default: true,
      description: "Regional and international postings via JobSpy.",
    },
  ],
  role_presets: [
    { id: "ai_ml", label: "AI / ML Engineer", keywords: ["AI Engineer"] },
    { id: "backend", label: "Backend Engineer", keywords: ["Backend Engineer"] },
    { id: "fullstack", label: "Fullstack Engineer", keywords: ["Fullstack Engineer"] },
    { id: "data", label: "Data Engineer / Scientist", keywords: ["Data Engineer"] },
  ],
  ats_presets: [
    {
      id: "anthropic",
      company: "Anthropic",
      provider: "greenhouse",
      ats_url: "https://boards.greenhouse.io/anthropic",
    },
  ],
};

describe("Phase 3 Jobs Onboarding, Scan Now, and Card Feed", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=jobs");
    vi.restoreAllMocks();
  });

  it("renders 1-click zero-state onboarding, submits selected roles/modes/ATS, and transitions to card feed", async () => {
    let hasWatch = false;
    let onboardPayload: unknown = null;

    const posting = {
      id: "job-1",
      primary_board: "linkedin",
      external_id: "li-1",
      apply_url: "https://vn.linkedin.com/jobs/view/ai-eng-1",
      title: "Senior AI Engineer",
      company: "VNG Cloud",
      location_raw: "TP.HCM",
      country: "Vietnam",
      city: "Ho Chi Minh City",
      role_category: "ai_ml",
      work_mode: "hybrid",
      seniority: "senior",
      employment_type: "full_time",
      salary_min: 35000000,
      salary_max: 55000000,
      salary_currency: "VND",
      salary_interval: "monthly",
      salary_raw: "35 - 55 triệu",
      source_tags: ["PyTorch", "RAG"],
      labels: ["ai-ml", "hybrid", "salary-disclosed"],
      skills: ["Python", "PyTorch", "RAG"],
      description_clean: "Build production RAG pipelines and LLM agents.",
      seen_sources: [
        {
          board: "linkedin",
          external_id: "li-1",
          apply_url: "https://vn.linkedin.com/jobs/view/ai-eng-1",
          seen_at: "2026-12-07T06:00:00Z",
        },
        {
          board: "indeed",
          external_id: "in-1",
          apply_url: "https://vn.indeed.com/viewjob?jk=in-1",
          seen_at: "2026-12-07T06:01:00Z",
        },
      ],
      status: "new",
      is_expired: false,
      expires_at: null,
      posted_at: "2026-12-07T05:00:00Z",
      first_seen_at: "2026-12-07T06:00:00Z",
      last_seen_at: "2026-12-07T06:00:00Z",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse(BOARDS_PAYLOAD);
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({
          watches: hasWatch
            ? [
                {
                  id: "watch-1",
                  name: "AI / ML Engineer · Backend Engineer",
                  keywords: ["AI Engineer", "Backend Engineer"],
                  location: "Ho Chi Minh City",
                  country: "Vietnam",
                  include_remote: true,
                  enabled_boards: ["linkedin", "indeed"],
                  ats_urls: ["https://boards.greenhouse.io/anthropic"],
                  results_per_board: 25,
                  max_age_days: 21,
                  is_enabled: true,
                  last_scanned_at: "2026-12-07T06:01:00Z",
                  created_at: "2026-12-07T06:00:00Z",
                  updated_at: "2026-12-07T06:01:00Z",
                },
              ]
            : [],
        });
      }
      if (url.endsWith("/api/v1/jobs/watches/onboarding")) {
        expect(init?.method).toBe("POST");
        onboardPayload = JSON.parse(String(init?.body ?? "{}"));
        hasWatch = true;
        return jsonResponse({
          watches: [
            {
              id: "watch-1",
              name: "AI / ML Engineer · Backend Engineer",
              keywords: ["AI Engineer", "Backend Engineer"],
              location: "Ho Chi Minh City",
              country: "Vietnam",
              include_remote: true,
              enabled_boards: ["linkedin", "indeed"],
              ats_urls: ["https://boards.greenhouse.io/anthropic"],
              results_per_board: 25,
              max_age_days: 21,
              is_enabled: true,
              last_scanned_at: "2026-12-07T06:01:00Z",
              created_at: "2026-12-07T06:00:00Z",
              updated_at: "2026-12-07T06:01:00Z",
            },
          ],
          sync: {
            run: {
              id: "run-1",
              trigger_type: "onboarding",
              status: "completed",
              boards_total: 2,
              boards_completed: 2,
              fetched_count: 1,
              inserted_count: 1,
              updated_count: 0,
              deduped_count: 1,
              pruned_count: 0,
              board_results: {},
              started_at: "2026-12-07T06:00:00Z",
              finished_at: "2026-12-07T06:01:00Z",
              error_summary: null,
            },
            already_running: false,
          },
        });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({
          run: hasWatch
            ? {
                id: "run-1",
                trigger_type: "onboarding",
                status: "completed",
                boards_total: 2,
                boards_completed: 2,
                fetched_count: 1,
                inserted_count: 1,
                updated_count: 0,
                deduped_count: 1,
                pruned_count: 0,
                board_results: {},
                started_at: "2026-12-07T06:00:00Z",
                finished_at: "2026-12-07T06:01:00Z",
                error_summary: null,
              }
            : null,
        });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: hasWatch ? [{ value: "ai_ml", count: 1 }] : [],
          work_modes: hasWatch ? [{ value: "hybrid", count: 1 }] : [],
          seniorities: hasWatch ? [{ value: "senior", count: 1 }] : [],
          boards: hasWatch ? [{ value: "linkedin", count: 1 }] : [],
          top_labels: [],
          top_skills: [],
        });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({
          postings: hasWatch ? [posting] : [],
          total: hasWatch ? 1 : 0,
          limit: 50,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByRole("heading", { name: /^jobs$/i })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: /set up your job scout/i })).toBeInTheDocument();

    // Select 2 roles, city, and starter ATS toggle.
    await user.click(screen.getByRole("button", { name: /ai \/ ml engineer/i }));
    await user.click(screen.getByRole("button", { name: /backend engineer/i }));
    await user.click(screen.getByRole("button", { name: /ho chi minh city/i }));
    await user.click(screen.getByRole("checkbox", { name: /include curated ai\/tech company ats/i }));

    await user.click(screen.getByRole("button", { name: /start scouting/i }));

    await waitFor(() => {
      expect(onboardPayload).not.toBeNull();
    });
    expect(onboardPayload).toMatchObject({
      roles: ["ai_ml", "backend"],
      cities: ["Ho Chi Minh City"],
      include_starter_ats: true,
    });

    // Scannable card feed renders with normalized salary, Work Mode, Role Category, tags, and Apply link.
    const titleHeading = await screen.findByRole("heading", { name: /senior ai engineer/i });
    const card = titleHeading.closest("article");
    expect(card).not.toBeNull();
    const cardQueries = within(card as HTMLElement);
    expect(cardQueries.getByText(/vng cloud/i)).toBeInTheDocument();
    expect(cardQueries.getByText(/35M–55M VND\/mo/i)).toBeInTheDocument();
    expect(cardQueries.getByText(/^Hybrid$/)).toBeInTheDocument();
    expect(cardQueries.getByText(/^2 boards$/i)).toBeInTheDocument();
    const applyLink = cardQueries.getByRole("link", { name: /apply/i });
    expect(applyLink).toHaveAttribute("href", "https://vn.linkedin.com/jobs/view/ai-eng-1");
    expect(applyLink).toHaveAttribute("target", "_blank");
  });

  it("supports Scan now trigger with live progress and quick Save status transition", async () => {
    let status: "new" | "saved" = "new";
    let scanRunning = false;

    const makePosting = () => ({
      id: "job-2",
      primary_board: "indeed",
      external_id: "in-2",
      apply_url: "https://vn.indeed.com/viewjob?jk=in-2",
      title: "Remote Backend Engineer",
      company: "Global Tech",
      location_raw: "Remote",
      country: "USA",
      city: null,
      role_category: "backend",
      work_mode: "remote",
      seniority: "mid",
      employment_type: "full_time",
      salary_min: 3000,
      salary_max: 4500,
      salary_currency: "USD",
      salary_interval: "monthly",
      salary_raw: "$3,000 - $4,500",
      source_tags: ["FastAPI", "PostgreSQL"],
      labels: ["backend", "remote", "salary-disclosed"],
      skills: ["Python", "FastAPI", "PostgreSQL"],
      description_clean: "Design reliable APIs.",
      seen_sources: [
        {
          board: "indeed",
          external_id: "in-2",
          apply_url: "https://vn.indeed.com/viewjob?jk=in-2",
          seen_at: "2026-12-07T06:00:00Z",
        },
      ],
      status,
      is_expired: false,
      expires_at: null,
      posted_at: "2026-12-07T05:00:00Z",
      first_seen_at: "2026-12-07T06:00:00Z",
      last_seen_at: "2026-12-07T06:00:00Z",
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse(BOARDS_PAYLOAD);
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({
          watches: [
            {
              id: "watch-2",
              name: "Backend Engineer",
              keywords: ["Backend Engineer"],
              location: "Remote",
              country: "Vietnam",
              include_remote: true,
              enabled_boards: ["linkedin", "indeed"],
              ats_urls: [],
              results_per_board: 25,
              max_age_days: 21,
              is_enabled: true,
              last_scanned_at: "2026-12-07T06:00:00Z",
              created_at: "2026-12-07T06:00:00Z",
              updated_at: "2026-12-07T06:00:00Z",
            },
          ],
        });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({
          run: {
            id: "run-2",
            trigger_type: "manual",
            status: scanRunning ? "running" : "completed",
            boards_total: 2,
            boards_completed: scanRunning ? 1 : 2,
            fetched_count: scanRunning ? 3 : 5,
            inserted_count: scanRunning ? 1 : 2,
            updated_count: 0,
            deduped_count: 0,
            pruned_count: 0,
            board_results: {},
            started_at: "2026-12-07T06:00:00Z",
            finished_at: scanRunning ? null : "2026-12-07T06:01:00Z",
            error_summary: null,
          },
        });
      }
      if (url.endsWith("/api/v1/jobs/sync")) {
        expect(init?.method).toBe("POST");
        scanRunning = true;
        return jsonResponse({
          run: {
            id: "run-3",
            trigger_type: "manual",
            status: "running",
            boards_total: 2,
            boards_completed: 1,
            fetched_count: 3,
            inserted_count: 1,
            updated_count: 0,
            deduped_count: 0,
            pruned_count: 0,
            board_results: {},
            started_at: "2026-12-07T06:02:00Z",
            finished_at: null,
            error_summary: null,
          },
          already_running: false,
        });
      }
      if (url.endsWith("/api/v1/jobs/postings/job-2/status")) {
        expect(init?.method).toBe("PATCH");
        status = "saved";
        return jsonResponse(makePosting());
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: [{ value: "backend", count: 1 }],
          work_modes: [{ value: "remote", count: 1 }],
          seniorities: [{ value: "mid", count: 1 }],
          boards: [{ value: "indeed", count: 1 }],
          top_labels: [],
          top_skills: [],
        });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({
          postings: [makePosting()],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByRole("heading", { name: /remote backend engineer/i })).toBeInTheDocument();
    expect(screen.getByText(/\$3,000–\$4,500\/mo/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^save$/i }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /^saved$/i })).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: /scan now/i }));
    expect(await screen.findByText(/1\/2 boards/i)).toBeInTheDocument();
  });

  it("renders per-board scan status/error pills and multi-source attribution badges", async () => {
    const posting = {
      id: "job-3",
      primary_board: "ats",
      external_id: "gh-1",
      apply_url: "https://boards.greenhouse.io/anthropic/jobs/1",
      title: "Staff ML Engineer",
      company: "Anthropic",
      location_raw: "Ho Chi Minh City",
      country: "Vietnam",
      city: "Ho Chi Minh City",
      role_category: "ai_ml",
      work_mode: "hybrid",
      seniority: "staff_lead",
      employment_type: "full_time",
      salary_min: 50000000,
      salary_max: 80000000,
      salary_currency: "VND",
      salary_interval: "monthly",
      salary_raw: "50 - 80 triệu",
      source_tags: ["Python", "PyTorch"],
      labels: ["ai-ml", "hybrid", "salary-disclosed"],
      skills: ["Python", "PyTorch"],
      description_clean: "Build safe frontier systems.",
      seen_sources: [
        {
          board: "ats",
          external_id: "gh-1",
          apply_url: "https://boards.greenhouse.io/anthropic/jobs/1",
          seen_at: "2026-12-07T06:00:00Z",
          ats_board_url: "https://boards.greenhouse.io/anthropic",
        },
        {
          board: "topdev",
          external_id: "td-1",
          apply_url: "https://topdev.vn/detail-jobs/staff-ml-1",
          seen_at: "2026-12-07T06:01:00Z",
        },
        {
          board: "linkedin",
          external_id: "li-1",
          apply_url: "https://vn.linkedin.com/jobs/view/staff-ml-1",
          seen_at: "2026-12-07T06:02:00Z",
        },
      ],
      status: "new",
      is_expired: false,
      expires_at: null,
      posted_at: "2026-12-07T05:00:00Z",
      first_seen_at: "2026-12-07T06:00:00Z",
      last_seen_at: "2026-12-07T06:02:00Z",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse(BOARDS_PAYLOAD);
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({
          watches: [
            {
              id: "watch-3",
              name: "All Tracks",
              keywords: ["ML Engineer"],
              location: "Ho Chi Minh City",
              country: "Vietnam",
              include_remote: true,
              enabled_boards: ["linkedin", "topdev", "itviec", "ats"],
              ats_urls: ["https://boards.greenhouse.io/anthropic"],
              results_per_board: 25,
              max_age_days: 21,
              is_enabled: true,
              last_scanned_at: "2026-12-07T06:02:00Z",
              created_at: "2026-12-07T06:00:00Z",
              updated_at: "2026-12-07T06:02:00Z",
            },
          ],
        });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({
          run: {
            id: "run-partial",
            trigger_type: "manual",
            status: "partial",
            boards_total: 3,
            boards_completed: 2,
            fetched_count: 14,
            inserted_count: 1,
            updated_count: 0,
            deduped_count: 2,
            pruned_count: 0,
            board_results: {
              ats: { status: "completed", fetched: 8, inserted: 1, updated: 0, deduped: 0, error: null },
              topdev: { status: "completed", fetched: 6, inserted: 0, updated: 0, deduped: 2, error: null },
              itviec: { status: "failed", fetched: 0, inserted: 0, updated: 0, deduped: 0, error: "ITViec returned HTTP 403" },
            },
            started_at: "2026-12-07T06:00:00Z",
            finished_at: "2026-12-07T06:02:00Z",
            error_summary: "ITViec returned HTTP 403",
          },
        });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: [{ value: "ai_ml", count: 1 }],
          work_modes: [{ value: "hybrid", count: 1 }],
          seniorities: [{ value: "staff_lead", count: 1 }],
          boards: [{ value: "ats", count: 1 }],
          top_labels: [],
          top_skills: [],
        });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({
          postings: [posting],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    expect(await screen.findByRole("heading", { name: /staff ml engineer/i })).toBeInTheDocument();
    expect(screen.getByText(/^3 boards$/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^TopDev$/i })).toHaveAttribute(
      "href",
      "https://topdev.vn/detail-jobs/staff-ml-1",
    );
    expect(screen.getByRole("link", { name: /^LinkedIn$/i })).toHaveAttribute(
      "href",
      "https://vn.linkedin.com/jobs/view/staff-ml-1",
    );

    const boardStatusRegion = screen.getByLabelText(/per-board scan status/i);
    expect(boardStatusRegion).toHaveTextContent(/Company ATS.*8/i);
    expect(boardStatusRegion).toHaveTextContent(/TopDev.*6/i);
    expect(boardStatusRegion).toHaveTextContent(/ITViec.*error/i);
    expect(screen.getByText(/some boards reported errors: itviec returned http 403/i)).toBeInTheDocument();
  });
});
