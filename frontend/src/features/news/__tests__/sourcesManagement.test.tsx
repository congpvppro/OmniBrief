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

interface MockSource {
  id: string;
  name: string;
  source_type: string;
  url: string;
  category: string;
  is_enabled: boolean;
  is_custom: boolean;
  last_fetched_at: string | null;
}

function installSourcesMock(initialSources: MockSource[]) {
  let sources = [...initialSources];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/v1/auth/me")) {
      return jsonResponse({
        user_id: "00000000-0000-0000-0000-000000000001",
        email: "owner@omnibrief.local",
        auth_mode: "cookie",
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
    if (url.endsWith("/api/v1/news/sources") && method === "GET") {
      return jsonResponse({ sources, total: sources.length });
    }
    if (url.endsWith("/api/v1/news/sources") && method === "POST") {
      expect(init?.credentials).toBe("include");
      const body = JSON.parse(String(init?.body)) as {
        name: string;
        url: string;
        category?: string;
      };
      if (body.url.includes("169.254.169.254") || body.url.includes("localhost")) {
        return problemResponse(
          422,
          "UNSAFE_SOURCE_URL",
          "Outbound URL targets a non-public IP literal.",
        );
      }
      if (sources.some((src) => src.url === body.url)) {
        return problemResponse(
          409,
          "DUPLICATE_SOURCE_URL",
          "A Source with this URL already exists.",
        );
      }
      const created: MockSource = {
        id: "22222222-2222-2222-2222-222222222222",
        name: body.name,
        source_type: "rss",
        url: body.url,
        category: body.category ?? "Custom RSS",
        is_enabled: true,
        is_custom: true,
        last_fetched_at: null,
      };
      sources = [...sources, created];
      return jsonResponse(created, 201);
    }
    if (url.includes("/api/v1/news/sources/") && method === "PATCH") {
      const id = url.split("/").pop() ?? "";
      const patch = JSON.parse(String(init?.body)) as { is_enabled?: boolean };
      sources = sources.map((src) =>
        src.id === id && typeof patch.is_enabled === "boolean"
          ? { ...src, is_enabled: patch.is_enabled }
          : src,
      );
      return jsonResponse(sources.find((src) => src.id === id));
    }
    if (url.includes("/api/v1/news/sources/") && method === "DELETE") {
      const id = url.split("/").pop() ?? "";
      sources = sources.filter((src) => src.id !== id);
      return new Response(null, { status: 204 });
    }

    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
}

describe("Sources Management Modal & SSRF Error Handling", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.dataset.theme = "dark";
    vi.restoreAllMocks();
  });

  it("displays inline SSRF and duplicate errors while preserving form input, and adds valid custom RSS", async () => {
    installSourcesMock([
      {
        id: "11111111-1111-1111-1111-111111111111",
        name: "OpenAI News",
        source_type: "rss",
        url: "https://openai.com/news/rss.xml",
        category: "AI Labs",
        is_enabled: true,
        is_custom: false,
        last_fetched_at: null,
      },
    ]);

    render(<App />);
    const user = userEvent.setup({ delay: null });

    await user.click(await screen.findByRole("button", { name: /^sources$/i }));
    const dialog = await screen.findByRole("dialog", { name: /sources/i });
    expect(within(dialog).getByText("OpenAI News")).toBeInTheDocument();

    const nameInput = within(dialog).getByLabelText(/source name/i);
    const urlInput = within(dialog).getByLabelText(/rss url/i);
    await user.type(nameInput, "Metadata Probe");
    await user.type(urlInput, "http://169.254.169.254/latest/meta-data/");
    await user.click(within(dialog).getByRole("button", { name: /add source/i }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Outbound URL targets a non-public IP literal.",
    );
    expect(nameInput).toHaveValue("Metadata Probe");
    expect(urlInput).toHaveValue("http://169.254.169.254/latest/meta-data/");

    await user.clear(nameInput);
    await user.clear(urlInput);
    await user.type(nameInput, "Custom AI Blog");
    await user.type(urlInput, "https://custom-ai.example.com/rss.xml");
    await user.click(within(dialog).getByRole("button", { name: /add source/i }));

    expect(await within(dialog).findByText("Custom AI Blog")).toBeInTheDocument();
    expect(within(dialog).queryByRole("alert")).not.toBeInTheDocument();

    await user.type(nameInput, "Duplicate AI Blog");
    await user.type(urlInput, "https://custom-ai.example.com/rss.xml");
    await user.click(within(dialog).getByRole("button", { name: /add source/i }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "A Source with this URL already exists.",
    );
  });

  it("toggles active/inactive state, removes custom Source, and closes on Escape", async () => {
    installSourcesMock([
      {
        id: "22222222-2222-2222-2222-222222222222",
        name: "Custom AI Blog",
        source_type: "rss",
        url: "https://custom-ai.example.com/rss.xml",
        category: "Custom RSS",
        is_enabled: true,
        is_custom: true,
        last_fetched_at: null,
      },
    ]);

    render(<App />);
    const user = userEvent.setup({ delay: null });

    await user.click(await screen.findByRole("button", { name: /^sources$/i }));
    const dialog = await screen.findByRole("dialog", { name: /sources/i });

    const toggleSwitch = within(dialog).getByRole("switch", {
      name: /toggle custom ai blog/i,
    });
    expect(toggleSwitch).toHaveAttribute("aria-checked", "true");
    await user.click(toggleSwitch);
    await waitFor(() => {
      expect(toggleSwitch).toHaveAttribute("aria-checked", "false");
    });

    await user.click(within(dialog).getByRole("button", { name: /remove custom ai blog/i }));
    await waitFor(() => {
      expect(within(dialog).queryByText("Custom AI Blog")).not.toBeInTheDocument();
    });

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });
});
