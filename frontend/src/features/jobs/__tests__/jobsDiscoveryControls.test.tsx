import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";
import type { JobPosting, JobWatch } from "../types";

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
    {
      id: "ats",
      name: "Company ATS",
      track: "ats",
      region: "Direct Company Careers",
      is_available: true,
      enabled_by_default: false,
      description: "Greenhouse, Lever, Ashby, and Workday company boards.",
    },
  ],
  role_presets: [
    { id: "ai_ml", label: "AI / ML Engineer", keywords: ["AI Engineer"] },
    { id: "backend", label: "Backend Engineer", keywords: ["Backend Engineer"] },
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

function makeWatch(overrides: Partial<JobWatch> = {}): JobWatch {
  return {
    id: "watch-1",
    name: "AI & Backend Watch",
    keywords: ["AI Engineer", "Backend Engineer"],
    location: "Ho Chi Minh City",
    country: "Vietnam",
    include_remote: true,
    enabled_boards: ["linkedin", "indeed"],
    ats_urls: ["https://boards.greenhouse.io/anthropic"],
    results_per_board: 25,
    max_age_days: 21,
    is_enabled: true,
    last_scanned_at: "2026-12-07T06:00:00Z",
    created_at: "2026-12-07T06:00:00Z",
    updated_at: "2026-12-07T06:00:00Z",
    ...overrides,
  };
}

function makePosting(overrides: Partial<JobPosting> = {}): JobPosting {
  return {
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
    salary_min: 35_000_000,
    salary_max: 55_000_000,
    salary_currency: "VND",
    salary_interval: "monthly",
    salary_raw: "35 - 55 triệu",
    source_tags: ["LLM Agents", "Kubernetes"],
    labels: ["ai-ml", "hybrid", "salary-disclosed"],
    skills: ["Python", "PyTorch"],
    description_clean:
      'Build RAG systems.\n\nUntrusted payload: <script>alert("xss")</script> and <img src=x onerror=alert(1)> must stay inert.',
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
        seen_at: "2026-12-07T06:05:00Z",
      },
    ],
    status: "new",
    is_expired: false,
    expires_at: "2026-12-31T23:59:59Z",
    posted_at: "2026-12-07T05:00:00Z",
    first_seen_at: "2026-12-07T06:00:00Z",
    last_seen_at: "2026-12-07T06:00:00Z",
    ...overrides,
  };
}

describe("Phase 3 Jobs Discovery Controls, Detail Drawer & Watch Manager", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/?tab=jobs");
    vi.restoreAllMocks();
  });

  it("applies server-backed facet filters, search query, and pagination", async () => {
    const allPostings: JobPosting[] = Array.from({ length: 26 }, (_, idx) => {
      const n = idx + 1;
      if (n === 1) {
        return makePosting({
          id: "job-1",
          title: "Senior AI Engineer",
          company: "VNG Cloud",
          role_category: "ai_ml",
          work_mode: "hybrid",
          primary_board: "linkedin",
          status: "new",
          salary_min: 35_000_000,
          salary_max: 55_000_000,
        });
      }
      if (n === 2) {
        return makePosting({
          id: "job-2",
          title: "Remote Backend Go Engineer",
          company: "Anthropic",
          role_category: "backend",
          work_mode: "remote",
          primary_board: "ats",
          status: "saved",
          salary_min: 180_000,
          salary_max: 220_000,
          salary_currency: "USD",
          salary_interval: "yearly",
          skills: ["Go", "PostgreSQL"],
        });
      }
      return makePosting({
        id: `job-${n}`,
        title: `Platform Engineer ${n}`,
        company: `Company ${n}`,
        role_category: "backend",
        work_mode: "onsite",
        primary_board: "indeed",
        status: "new",
        salary_min: null,
        salary_max: null,
        salary_raw: null,
      });
    });

    const capturedPostingUrls: string[] = [];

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
        return jsonResponse({ watches: [makeWatch()] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: [
            { value: "backend", count: 25 },
            { value: "ai_ml", count: 1 },
          ],
          work_modes: [
            { value: "onsite", count: 24 },
            { value: "hybrid", count: 1 },
            { value: "remote", count: 1 },
          ],
          seniorities: [{ value: "senior", count: 26 }],
          boards: [
            { value: "indeed", count: 24 },
            { value: "linkedin", count: 1 },
            { value: "ats", count: 1 },
          ],
          top_labels: [{ value: "ai-ml", count: 1 }],
          top_skills: [
            { value: "Python", count: 1 },
            { value: "Go", count: 1 },
          ],
        });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        capturedPostingUrls.push(url);
        const parsed = new URL(url, "http://localhost");
        const statusParam = parsed.searchParams.get("status");
        const roleParam = parsed.searchParams.get("role_category");
        const modeParam = parsed.searchParams.get("work_mode");
        const boardParam = parsed.searchParams.get("board");
        const salaryParam = parsed.searchParams.get("salary_disclosed") === "true";
        const qParam = (parsed.searchParams.get("q") ?? "").toLowerCase();
        const limit = Number(parsed.searchParams.get("limit") ?? "24");
        const offset = Number(parsed.searchParams.get("offset") ?? "0");

        const filtered = allPostings.filter((item) => {
          if (statusParam && item.status !== statusParam) return false;
          if (roleParam && item.role_category !== roleParam) return false;
          if (modeParam && item.work_mode !== modeParam) return false;
          if (boardParam && item.primary_board !== boardParam) return false;
          if (salaryParam && item.salary_min === null && item.salary_max === null) return false;
          if (qParam && !`${item.title} ${item.company}`.toLowerCase().includes(qParam)) return false;
          return true;
        });
        return jsonResponse({
          postings: filtered.slice(offset, offset + limit),
          total: filtered.length,
          limit,
          offset,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByText(/showing 1–24 of 26/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^senior ai engineer$/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^platform engineer 25$/i })).not.toBeInTheDocument();

    // Pagination: Next -> page 2 (items 25-26), Previous -> page 1.
    await user.click(screen.getByRole("button", { name: /^next$/i }));
    expect(await screen.findByText(/showing 25–26 of 26/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^platform engineer 25$/i })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^previous$/i }));
    expect(await screen.findByText(/showing 1–24 of 26/i)).toBeInTheDocument();

    // Filter by work mode chip (Remote) + role category + board + salary disclosed + query.
    const workModeGroup = screen.getByRole("group", { name: /filter by work mode/i });
    await user.click(within(workModeGroup).getByRole("button", { name: /remote/i }));
    expect(await screen.findByRole("button", { name: /^remote backend go engineer$/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^senior ai engineer$/i })).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText(/filter by role category/i), "backend");
    await user.selectOptions(screen.getByLabelText(/filter by job board/i), "ats");
    await user.click(screen.getByRole("button", { name: /salary disclosed/i }));

    await waitFor(() => {
      const latestUrl = capturedPostingUrls[capturedPostingUrls.length - 1] ?? "";
      expect(latestUrl).toContain("work_mode=remote");
      expect(latestUrl).toContain("role_category=backend");
      expect(latestUrl).toContain("board=ats");
      expect(latestUrl).toContain("salary_disclosed=true");
    });

    // Switch status tab to Saved and search by query.
    await user.click(screen.getByRole("tab", { name: /^saved$/i }));
    const searchInput = screen.getByLabelText(/filter job postings/i);
    await user.type(searchInput, "Anthropic");
    await user.keyboard("{Enter}");

    await waitFor(() => {
      const latestUrl = capturedPostingUrls[capturedPostingUrls.length - 1] ?? "";
      expect(latestUrl).toContain("status=saved");
      expect(latestUrl).toContain("q=Anthropic");
    });
    expect(screen.getByRole("button", { name: /^remote backend go engineer$/i })).toBeInTheDocument();

    // Clear filters resets back to full feed.
    await user.click(screen.getByRole("button", { name: /clear filters/i }));
    expect(await screen.findByText(/showing 1–24 of 26/i)).toBeInTheDocument();
  });

  it("transitions status 1-click without opening detail drawer, and renders XSS-safe JobDetailDrawer on card click", async () => {
    let currentPosting = makePosting();
    let detailFetchCount = 0;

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
        return jsonResponse({ watches: [makeWatch()] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: [{ value: "ai_ml", count: 1 }],
          work_modes: [{ value: "hybrid", count: 1 }],
          seniorities: [{ value: "senior", count: 1 }],
          boards: [{ value: "linkedin", count: 1 }],
          top_labels: [{ value: "ai-ml", count: 1 }],
          top_skills: [
            { value: "Python", count: 1 },
            { value: "PyTorch", count: 1 },
          ],
        });
      }
      if (url.endsWith("/api/v1/jobs/postings/job-1/status")) {
        expect(init?.method).toBe("PATCH");
        const body = JSON.parse(String(init?.body ?? "{}")) as { status: JobPosting["status"] };
        currentPosting = { ...currentPosting, status: body.status };
        return jsonResponse(currentPosting);
      }
      if (url.endsWith("/api/v1/jobs/postings/job-1")) {
        detailFetchCount += 1;
        return jsonResponse(currentPosting);
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({
          postings: [currentPosting],
          total: 1,
          limit: 24,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const titleButton = await screen.findByRole("button", { name: /^senior ai engineer$/i });

    // 1-click Save, Mark applied, and Ignore must stopPropagation and NOT open the detail drawer.
    await user.click(screen.getByRole("button", { name: /^save$/i }));
    expect(await screen.findByRole("button", { name: /^saved$/i })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /mark applied/i }));
    expect(await screen.findByRole("button", { name: /^applied$/i })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /ignore senior ai engineer/i }));
    await waitFor(() => {
      expect(currentPosting.status).toBe("ignored");
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(detailFetchCount).toBe(0);

    // Clicking card title opens the slide-over JobDetailDrawer.
    await user.click(titleButton);

    const dialog = await screen.findByRole("dialog", { name: /senior ai engineer/i });
    expect(detailFetchCount).toBe(1);

    const drawer = within(dialog);
    expect(drawer.getByText(/<script>alert\("xss"\)<\/script>/i)).toBeInTheDocument();
    expect(drawer.getByText(/<img src=x onerror=alert\(1\)>/i)).toBeInTheDocument();
    expect(dialog.querySelector("script")).toBeNull();
    expect(dialog.querySelector("img")).toBeNull();

    // Source tags, skills, labels, deadline, contributing sources, and Apply Now link are rendered.
    expect(drawer.getByText("LLM Agents")).toBeInTheDocument();
    expect(drawer.getByText("Kubernetes")).toBeInTheDocument();
    expect(drawer.getByRole("button", { name: "Python" })).toBeInTheDocument();
    expect(drawer.getByRole("button", { name: "PyTorch" })).toBeInTheDocument();
    expect(drawer.getByRole("button", { name: "ai-ml" })).toBeInTheDocument();
    expect(drawer.getByText(/deadline 2026-12-31/i)).toBeInTheDocument();
    expect(drawer.getByText(/seen across 2 source\(s\)/i)).toBeInTheDocument();
    const sourceLinks = drawer.getAllByRole("link", { name: /open listing/i });
    expect(sourceLinks).toHaveLength(2);
    const applyNow = drawer.getByRole("link", { name: /apply now/i });
    expect(applyNow).toHaveAttribute("href", "https://vn.linkedin.com/jobs/view/ai-eng-1");

    // Escape closes the drawer cleanly and restores focus.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(document.activeElement).toBe(titleButton);

    // Clicking the card body also opens the drawer, and clicking a skill applies the skill filter.
    await user.click(screen.getByText("VNG Cloud"));
    const reopenedDialog = await screen.findByRole("dialog", { name: /senior ai engineer/i });
    await user.click(within(reopenedDialog).getByRole("button", { name: "Python" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /remove skill filter python/i })).toBeInTheDocument();
  });

  it("supports JobWatchesModal create, SSRF rejection inline error, edit, toggle, and delete", async () => {
    let watches: JobWatch[] = [makeWatch()];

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
      if (url.endsWith("/api/v1/jobs/watches") && (!init?.method || init.method === "GET")) {
        return jsonResponse({ watches });
      }
      if (url.endsWith("/api/v1/jobs/watches") && init?.method === "POST") {
        const payload = JSON.parse(String(init.body ?? "{}")) as {
          name: string;
          keywords: string[];
          location: string | null;
          country: string;
          include_remote: boolean;
          enabled_boards: string[];
          ats_urls: string[];
        };
        if (payload.ats_urls.some((entry) => entry.includes("127.0.0.1"))) {
          return jsonResponse(
            {
              type: "about:blank",
              title: "Unsafe Job Watch URL",
              status: 400,
              detail: "ATS board URL rejected by outbound safety policy: Private or loopback IP blocked.",
              code: "JOB_WATCH_URL_UNSAFE",
              trace_id: "trace-ssrf",
            },
            400,
            "application/problem+json",
          );
        }
        const created = makeWatch({
          id: "watch-2",
          name: payload.name,
          keywords: payload.keywords,
          location: payload.location,
          country: payload.country,
          include_remote: payload.include_remote,
          enabled_boards: payload.enabled_boards,
          ats_urls: payload.ats_urls,
        });
        watches = [created, ...watches];
        return jsonResponse(created);
      }
      if (url.includes("/api/v1/jobs/watches/") && init?.method === "PATCH") {
        const watchId = url.split("/").pop() ?? "";
        const payload = JSON.parse(String(init.body ?? "{}")) as Partial<JobWatch>;
        watches = watches.map((item) => (item.id === watchId ? { ...item, ...payload } : item));
        const updated = watches.find((item) => item.id === watchId);
        return jsonResponse(updated);
      }
      if (url.includes("/api/v1/jobs/watches/") && init?.method === "DELETE") {
        const watchId = url.split("/").pop() ?? "";
        watches = watches.filter((item) => item.id !== watchId);
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        return jsonResponse({
          role_categories: [],
          work_modes: [],
          seniorities: [],
          boards: [],
          top_labels: [],
          top_skills: [],
        });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({
          postings: [makePosting()],
          total: 1,
          limit: 24,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const watchesBtn = await screen.findByRole("button", { name: /^watches$/i });
    await user.click(watchesBtn);

    const dialog = await screen.findByRole("dialog", { name: /job watches/i });
    const modal = within(dialog);
    expect(document.activeElement).toBe(modal.getByLabelText(/watch name/i));

    // Attempt to create a watch with a loopback SSRF URL -> shows inline alert error.
    await user.type(modal.getByLabelText(/watch name/i), "Internal Probe");
    await user.type(modal.getByLabelText(/keywords/i), "Security Engineer");
    await user.type(modal.getByLabelText(/custom ats company urls/i), "http://127.0.0.1:8080/internal");
    await user.click(modal.getByRole("button", { name: /add watch/i }));

    const alertBox = await modal.findByRole("alert");
    expect(alertBox).toHaveTextContent(/private or loopback ip blocked/i);

    // Replace with safe ATS URL and submit -> watch is created.
    const atsInput = modal.getByLabelText(/custom ats company urls/i);
    await user.clear(atsInput);
    await user.type(atsInput, "https://jobs.lever.co/openai");
    await user.click(modal.getByRole("button", { name: /add watch/i }));

    expect(await modal.findByText("Internal Probe")).toBeInTheDocument();
    expect(modal.getByText(/2 enabled · 2 total/i)).toBeInTheDocument();

    // Edit the created watch.
    await user.click(modal.getByRole("button", { name: /edit internal probe/i }));
    const nameInput = modal.getByLabelText(/watch name/i);
    await user.clear(nameInput);
    await user.type(nameInput, "OpenAI Security");
    await user.click(modal.getByRole("button", { name: /save watch/i }));
    expect(await modal.findByText("OpenAI Security")).toBeInTheDocument();

    // Toggle enabled -> paused.
    const toggleSwitch = modal.getByRole("switch", { name: /toggle openai security/i });
    expect(toggleSwitch).toHaveAttribute("aria-checked", "true");
    await user.click(toggleSwitch);
    await waitFor(() => {
      expect(modal.getByRole("switch", { name: /toggle openai security/i })).toHaveAttribute(
        "aria-checked",
        "false",
      );
    });

    // Delete the watch.
    await user.click(modal.getByRole("button", { name: /delete openai security/i }));
    await waitFor(() => {
      expect(modal.queryByText("OpenAI Security")).not.toBeInTheDocument();
    });
    expect(modal.getByText(/1 enabled · 1 total/i)).toBeInTheDocument();

    // Escape closes modal and restores focus to Watches button.
    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(document.activeElement).toBe(watchesBtn);
  });

  it("toggles Show expired on Saved/Applied tabs, renders Expired badges, and supports manual delete from card and drawer", async () => {
    let postings: JobPosting[] = [
      makePosting({
        id: "job-active",
        title: "Active Backend Engineer",
        company: "Acme Corp",
        status: "saved",
        is_expired: false,
      }),
      makePosting({
        id: "job-expired-saved",
        title: "Expired Saved ML Engineer",
        company: "Anthropic",
        status: "saved",
        is_expired: true,
        expires_at: "2026-12-01T00:00:00Z",
      }),
      makePosting({
        id: "job-expired-applied",
        title: "Expired Applied Systems Engineer",
        company: "Vercel",
        status: "applied",
        is_expired: true,
        expires_at: "2026-12-02T00:00:00Z",
      }),
    ];

    const deletedIds: string[] = [];
    const capturedFacetUrls: string[] = [];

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
        return jsonResponse({ watches: [makeWatch()] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings/facets")) {
        capturedFacetUrls.push(url);
        return jsonResponse({
          role_categories: [{ value: "ai_ml", count: postings.length }],
          work_modes: [{ value: "hybrid", count: postings.length }],
          seniorities: [{ value: "senior", count: postings.length }],
          boards: [{ value: "linkedin", count: postings.length }],
          top_labels: [],
          top_skills: [],
        });
      }
      if (url.includes("/api/v1/jobs/postings/") && init?.method === "DELETE") {
        const postingId = url.split("/").pop() ?? "";
        deletedIds.push(postingId);
        postings = postings.filter((item) => item.id !== postingId);
        return new Response(null, { status: 204 });
      }
      if (url.includes("/api/v1/jobs/postings/") && (!init?.method || init.method === "GET")) {
        const postingId = url.split("/").pop() ?? "";
        const found = postings.find((item) => item.id === postingId);
        if (!found) {
          return jsonResponse(
            {
              type: "about:blank",
              title: "Job posting not found",
              status: 404,
              detail: "Requested Job Posting was not found.",
              code: "JOB_POSTING_NOT_FOUND",
            },
            404,
            "application/problem+json",
          );
        }
        return jsonResponse(found);
      }
      if (url.includes("/api/v1/jobs/postings")) {
        const parsed = new URL(url, "http://localhost");
        const statusParam = parsed.searchParams.get("status");
        const includeExpired = parsed.searchParams.get("include_expired") === "true";
        const filtered = postings.filter((item) => {
          if (!includeExpired && item.is_expired) return false;
          if (statusParam && item.status !== statusParam) return false;
          return true;
        });
        return jsonResponse({
          postings: filtered,
          total: filtered.length,
          limit: 24,
          offset: 0,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    // Default feed hides expired items.
    expect(await screen.findByRole("button", { name: /^active backend engineer$/i })).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^expired saved ml engineer$/i }),
    ).not.toBeInTheDocument();

    // Switch to Saved tab and enable "Show expired".
    await user.click(screen.getByRole("tab", { name: /^saved$/i }));
    const showExpiredBtn = screen.getByRole("button", { name: /show expired/i });
    expect(showExpiredBtn).toHaveAttribute("aria-pressed", "false");
    await user.click(showExpiredBtn);

    expect(
      await screen.findByRole("button", { name: /^expired saved ml engineer$/i }),
    ).toBeInTheDocument();
    expect(showExpiredBtn).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => {
      const lastFacets = capturedFacetUrls[capturedFacetUrls.length - 1] ?? "";
      expect(lastFacets).toContain("include_expired=true");
    });

    // Expired badge appears on the card and inside JobDetailDrawer.
    const expiredTitleBtn = screen.getByRole("button", { name: /^expired saved ml engineer$/i });
    const expiredCard = expiredTitleBtn.closest("article");
    expect(expiredCard).not.toBeNull();
    expect(within(expiredCard as HTMLElement).getByText(/^expired$/i)).toBeInTheDocument();

    await user.click(expiredTitleBtn);
    const dialog = await screen.findByRole("dialog", { name: /expired saved ml engineer/i });
    const drawer = within(dialog);
    expect(drawer.getByText(/^expired$/i)).toBeInTheDocument();

    // Manual delete inside JobDetailDrawer calls DELETE, closes drawer, and removes card.
    await user.click(drawer.getByRole("button", { name: /^delete$/i }));
    await waitFor(() => {
      expect(deletedIds).toEqual(["job-expired-saved"]);
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /^expired saved ml engineer$/i }),
    ).not.toBeInTheDocument();

    // Switch to Applied tab and verify card-level manual delete stops propagation (no drawer).
    await user.click(screen.getByRole("tab", { name: /^applied$/i }));
    expect(
      await screen.findByRole("button", { name: /^expired applied systems engineer$/i }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: /delete expired applied systems engineer/i }),
    );
    await waitFor(() => {
      expect(deletedIds).toEqual(["job-expired-saved", "job-expired-applied"]);
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^expired applied systems engineer$/i }),
    ).not.toBeInTheDocument();
  });
});
