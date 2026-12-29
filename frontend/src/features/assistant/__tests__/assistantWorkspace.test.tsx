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

function sseResponse(events: Array<{ event: string; data: unknown }>): Response {
  const payload = events
    .map((item) => `event: ${item.event}\ndata: ${JSON.stringify(item.data)}\n\n`)
    .join("");
  return new Response(payload, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("AssistantWorkspace", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("streams response events, renders Evidence panel, and triggers tab jump", async () => {
    const user = userEvent.setup();
    const navigateSpy = vi.fn();
    let sessionListCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/v1/chat/sessions" && method === "GET") {
        sessionListCalls += 1;
        if (sessionListCalls === 1) {
          return jsonResponse({ sessions: [] });
        }
        return jsonResponse({
          sessions: [
            {
              id: "sess-1",
              title: "AI News brief",
              created_at: "2026-12-14T10:00:00Z",
              updated_at: "2026-12-14T10:01:00Z",
            },
          ],
        });
      }

      if (url === "/api/v1/chat/sessions" && method === "POST") {
        return jsonResponse(
          {
            id: "sess-1",
            title: "New conversation",
            created_at: "2026-12-14T10:00:00Z",
            updated_at: "2026-12-14T10:00:00Z",
          },
          201,
        );
      }

      if (url === "/api/v1/chat/sessions/sess-1/messages" && method === "POST") {
        return sseResponse([
          { event: "status", data: { node: "intent_router", message: "Routing" } },
          { event: "tool_call", data: { tool: "search_ai_news", status: "completed" } },
          {
            event: "evidence",
            data: {
              evidence: [
                {
                  domain: "news",
                  source_id: "art-1",
                  title: "OpenAI Adaptive Compute Update",
                  locator: "article:summary",
                  content_hash: "hash-1",
                  canonical_url: "https://openai.com/news/adaptive-compute",
                  score: 0.91,
                  excerpt: "Improved coding reasoning latency.",
                  published_at: "2026-12-14T08:00:00Z",
                },
              ],
            },
          },
          { event: "token", data: { delta: "Here is today's summary [1]." } },
          {
            event: "done",
            data: {
              session_id: "sess-1",
              answer: "Here is today's summary [1].",
              evidence: [
                {
                  domain: "news",
                  source_id: "art-1",
                  title: "OpenAI Adaptive Compute Update",
                  locator: "article:summary",
                  content_hash: "hash-1",
                  canonical_url: "https://openai.com/news/adaptive-compute",
                  score: 0.91,
                  excerpt: "Improved coding reasoning latency.",
                  published_at: "2026-12-14T08:00:00Z",
                },
              ],
              missing_info: [],
              route_trace: ["intent_router", "agent_node", "tools_node"],
              tool_calls: ["search_ai_news"],
              message_id: "msg-1",
            },
          },
        ]);
      }

      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AssistantWorkspace onNavigateTab={navigateSpy} />);

    expect(await screen.findByText(/ask across your omnibrief workspace/i)).toBeInTheDocument();

    const input = screen.getByLabelText("Ask OmniBrief Assistant");
    await user.type(input, "Summarize AI news");
    await user.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByText("Here is today's summary [1].")).toBeInTheDocument();
    expect(screen.getByText("OpenAI Adaptive Compute Update")).toBeInTheDocument();
    expect(screen.getByText("tool: search_ai_news")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /open daily brief/i }));
    expect(navigateSpy).toHaveBeenCalledWith("news");
  });

  it("loads saved session history and supports session deletion", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/v1/chat/sessions" && method === "GET") {
        return jsonResponse({
          sessions: [
            {
              id: "sess-existing",
              title: "Jobs Hunt",
              created_at: "2026-12-14T09:00:00Z",
              updated_at: "2026-12-14T09:05:00Z",
            },
          ],
        });
      }

      if (url === "/api/v1/chat/sessions/sess-existing" && method === "GET") {
        return jsonResponse({
          session: {
            id: "sess-existing",
            title: "Jobs Hunt",
            created_at: "2026-12-14T09:00:00Z",
            updated_at: "2026-12-14T09:05:00Z",
          },
          messages: [
            {
              id: "m1",
              session_id: "sess-existing",
              role: "user",
              content: "Find AI jobs",
              evidence: [],
              metadata: {},
              created_at: "2026-12-14T09:01:00Z",
            },
            {
              id: "m2",
              session_id: "sess-existing",
              role: "assistant",
              content: "Found Senior AI Engineer [1].",
              evidence: [
                {
                  domain: "jobs",
                  source_id: "job-1",
                  title: "Senior AI Engineer - FPT Software",
                  locator: "job:status=saved",
                  content_hash: "jh-1",
                  canonical_url: "https://linkedin.com/jobs/view/1",
                  score: 0.95,
                  excerpt: "Hybrid Python & LangGraph role.",
                  published_at: null,
                },
              ],
              metadata: { tool_calls: ["search_jobs"], route_trace: [], missing_info: [] },
              created_at: "2026-12-14T09:02:00Z",
            },
          ],
        });
      }

      if (url === "/api/v1/chat/sessions/sess-existing" && method === "DELETE") {
        return new Response(null, { status: 204 });
      }

      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AssistantWorkspace onNavigateTab={vi.fn()} />);

    expect(await screen.findByText("Found Senior AI Engineer [1].")).toBeInTheDocument();
    expect(screen.getByText("Senior AI Engineer - FPT Software")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Delete conversation Jobs Hunt" }));
    await waitFor(() => {
      expect(screen.getByText(/no conversations yet/i)).toBeInTheDocument();
    });
  });

  it("drops unsafe javascript: URLs from Evidence source links", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";

      if (url === "/api/v1/chat/sessions" && method === "GET") {
        return jsonResponse({
          sessions: [
            {
              id: "sess-xss",
              title: "Safety Check",
              created_at: "2026-12-14T09:00:00Z",
              updated_at: "2026-12-14T09:05:00Z",
            },
          ],
        });
      }

      if (url === "/api/v1/chat/sessions/sess-xss" && method === "GET") {
        return jsonResponse({
          session: {
            id: "sess-xss",
            title: "Safety Check",
            created_at: "2026-12-14T09:00:00Z",
            updated_at: "2026-12-14T09:05:00Z",
          },
          messages: [
            {
              id: "m1",
              session_id: "sess-xss",
              role: "assistant",
              content: "Checked links [1][2].",
              evidence: [
                {
                  domain: "news",
                  source_id: "art-safe",
                  title: "Safe Article",
                  locator: "web:1",
                  content_hash: "h-safe",
                  canonical_url: "https://example.com/safe",
                  score: 0.9,
                  excerpt: "Valid link.",
                  published_at: null,
                },
                {
                  domain: "news",
                  source_id: "art-bad",
                  title: "Unsafe Article",
                  locator: "web:2",
                  content_hash: "h-bad",
                  canonical_url: "javascript:alert(1)",
                  score: 0.8,
                  excerpt: "Should not link.",
                  published_at: null,
                },
              ],
              metadata: { tool_calls: [], route_trace: [], missing_info: [] },
              created_at: "2026-12-14T09:02:00Z",
            },
          ],
        });
      }

      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<AssistantWorkspace onNavigateTab={vi.fn()} />);

    expect(await screen.findByText("Unsafe Article")).toBeInTheDocument();
    const links = screen.getAllByRole("link", { name: /open source/i });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "https://example.com/safe");
  });
});
