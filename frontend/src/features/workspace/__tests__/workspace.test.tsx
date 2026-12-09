import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "../../../App";

function jsonResponse(body: unknown, status = 200, contentType = "application/json"): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": contentType },
  });
}

function problemResponse(status: number, code: string, detail: string): Response {
  return jsonResponse(
    {
      type: `https://omnibrief.local/problems/${code.toLowerCase()}`,
      title: code,
      status,
      detail,
      code,
      trace_id: "test-trace-id",
    },
    status,
    "application/problem+json",
  );
}

describe("OmniBrief Owner Login & Dark Mode Shell", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState({}, "", "/");
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("renders Login gate on 401 and displays RFC 9457 error detail while preserving email", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return problemResponse(401, "AUTH_REQUIRED", "Authentication is required.");
      }
      if (url.endsWith("/api/v1/auth/login")) {
        return problemResponse(401, "INVALID_CREDENTIALS", "Invalid owner email or password.");
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    const emailInput = await screen.findByLabelText(/owner email/i);
    const passwordInput = screen.getByLabelText(/password/i);

    await user.type(emailInput, "owner@omnibrief.local");
    await user.type(passwordInput, "wrong-password");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Invalid owner email or password.",
    );
    expect(emailInput).toHaveValue("owner@omnibrief.local");
  });

  it("authenticates with credentials included and lands on empty Daily Brief Dark Mode shell", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return problemResponse(401, "AUTH_REQUIRED", "Authentication is required.");
      }
      if (url.endsWith("/api/v1/auth/login")) {
        expect(init?.credentials).toBe("include");
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 0,
          limit: 50,
          offset: 0,
          articles: [],
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse({ boards: [], role_presets: [], ats_presets: [] });
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({ watches: [] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({ postings: [], total: 0, limit: 50, offset: 0 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    await user.type(await screen.findByLabelText(/owner email/i), "owner@omnibrief.local");
    await user.type(screen.getByLabelText(/password/i), "correct-horse-battery-staple");
    await user.click(screen.getByRole("button", { name: /sign in/i }));

    expect(
      await screen.findByRole("heading", { name: /daily brief/i }),
    ).toBeInTheDocument();
    expect(await screen.findByText(/no curated articles yet/i)).toBeInTheDocument();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("supports Light/Dark toggle, quiet upcoming-phase nav, keyboard landmarks, and sign out", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        expect(init?.method).toBe("POST");
        expect(init?.credentials).toBe("include");
        return jsonResponse({ status: "logged_out" });
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 0,
          limit: 50,
          offset: 0,
          articles: [],
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse({ boards: [], role_presets: [], ats_presets: [] });
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({ watches: [] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({ postings: [], total: 0, limit: 50, offset: 0 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    expect(await screen.findByRole("heading", { name: /daily brief/i })).toBeInTheDocument();

    const skipLink = screen.getByRole("link", { name: /skip to content/i });
    expect(skipLink).toHaveAttribute("href", "#main-content");

    const activeNav = screen.getByRole("button", { name: /daily brief/i });
    expect(activeNav).toHaveAttribute("aria-current", "page");
    expect(screen.getByText("Phase 3")).toBeInTheDocument();

    const shellGrid = screen.getByTestId("workspace-shell-grid");
    expect(shellGrid.className).toContain("lg:h-screen");
    expect(shellGrid.className).toContain("lg:overflow-hidden");
    expect(screen.getByTestId("rail-resize-handle")).toHaveAttribute("role", "separator");
    expect(screen.queryByLabelText("Article Reader")).not.toBeInTheDocument();

    const assistantNav = screen.getByRole("button", { name: /assistant/i });
    expect(assistantNav).toBeDisabled();
    expect(assistantNav).toHaveAttribute("aria-disabled", "true");

    const jobsNav = screen.getByRole("button", { name: /jobs/i });
    expect(jobsNav).toBeEnabled();

    const emailsNav = screen.getByRole("button", { name: /emails/i });
    expect(emailsNav).toBeEnabled();

    // Switch to Jobs tab: viewport-locked shell & ?tab=jobs URL sync.
    await user.click(jobsNav);
    expect(jobsNav).toHaveAttribute("aria-current", "page");
    expect(window.location.search).toBe("?tab=jobs");
    expect(shellGrid.className).toContain("lg:h-screen");
    expect(await screen.findByRole("heading", { name: /jobs/i })).toBeInTheDocument();

    // Switch back to Daily Brief: clears tab query param & keeps Reader closed until item selected.
    await user.click(activeNav);
    expect(window.location.search).toBe("");
    expect(shellGrid.className).toContain("lg:h-screen");
    expect(screen.queryByLabelText("Article Reader")).not.toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: /daily brief/i })).toBeInTheDocument();

    const themeToggle = screen.getByRole("button", { name: /switch to light theme/i });
    await user.click(themeToggle);
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem("omnibrief_theme")).toBe("light");

    await user.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => {
      expect(screen.getByLabelText(/owner email/i)).toBeInTheDocument();
    });
  });

  it("displays an inline error alert inside WorkspaceShell when sign out fails", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user_id: "00000000-0000-0000-0000-000000000001",
          email: "owner@omnibrief.local",
          auth_mode: "cookie",
        });
      }
      if (url.endsWith("/api/v1/auth/logout")) {
        return problemResponse(503, "SERVICE_UNAVAILABLE", "Sign out temporarily unavailable.");
      }
      if (url.includes("/api/v1/news/brief/dates")) {
        return jsonResponse({
          timezone: "Asia/Ho_Chi_Minh",
          dates: [],
        });
      }
      if (url.includes("/api/v1/news/brief")) {
        return jsonResponse({
          date: "2026-12-03",
          timezone: "Asia/Ho_Chi_Minh",
          total: 0,
          limit: 50,
          offset: 0,
          articles: [],
        });
      }
      if (url.endsWith("/api/v1/news/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.endsWith("/api/v1/jobs/boards")) {
        return jsonResponse({ boards: [], role_presets: [], ats_presets: [] });
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({ watches: [] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({ postings: [], total: 0, limit: 50, offset: 0 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    const user = userEvent.setup();

    await screen.findByRole("heading", { name: /daily brief/i });
    await user.click(screen.getByRole("button", { name: /sign out/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Sign out temporarily unavailable.",
    );
  });

  it("deep-links to ?tab=jobs with full-canvas layout while keeping Assistant disabled", async () => {
    window.history.replaceState({}, "", "/?tab=jobs");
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
        return jsonResponse({ boards: [], role_presets: [], ats_presets: [] });
      }
      if (url.endsWith("/api/v1/jobs/watches")) {
        return jsonResponse({ watches: [] });
      }
      if (url.endsWith("/api/v1/jobs/sync/latest")) {
        return jsonResponse({ run: null });
      }
      if (url.includes("/api/v1/jobs/postings")) {
        return jsonResponse({ postings: [], total: 0, limit: 50, offset: 0 });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    expect(await screen.findByRole("heading", { name: /jobs/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /jobs/i })).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("workspace-shell-grid").className).toContain("lg:h-screen");
    expect(screen.getByRole("button", { name: /assistant/i })).toBeDisabled();
  });
});
