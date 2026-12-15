import { ApiProblemError, apiRequest } from "../../shared/api/client";
import type {
  ChatMessage,
  ChatMessageMetadata,
  ChatRole,
  ChatSession,
  ChatSessionDetail,
  ChatStreamEvent,
  EvidenceReference,
} from "./types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function readString(raw: Record<string, unknown>, key: string, fallback = ""): string {
  const val = raw[key];
  return typeof val === "string" ? val : fallback;
}

function readNullableString(raw: Record<string, unknown>, key: string): string | null {
  const val = raw[key];
  return typeof val === "string" && val.length > 0 ? val : null;
}

function readNumber(raw: Record<string, unknown>, key: string, fallback = 0): number {
  const val = raw[key];
  return typeof val === "number" && Number.isFinite(val) ? val : fallback;
}

function readStringArray(raw: unknown): string[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter((item): item is string => typeof item === "string");
}

function parseEvidenceItem(raw: unknown): EvidenceReference | null {
  if (!isRecord(raw)) {
    return null;
  }
  const title = readString(raw, "title").trim();
  const domain = readString(raw, "domain", "news").trim();
  if (!title && !readString(raw, "canonical_url").trim()) {
    return null;
  }
  return {
    domain,
    source_id: readString(raw, "source_id"),
    title: title || readString(raw, "canonical_url", "Evidence source"),
    locator: readString(raw, "locator"),
    content_hash: readString(raw, "content_hash"),
    canonical_url: readNullableString(raw, "canonical_url"),
    score: readNumber(raw, "score", 0.5),
    excerpt: readString(raw, "excerpt"),
    published_at: readNullableString(raw, "published_at"),
  };
}

export function parseEvidenceList(raw: unknown): EvidenceReference[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  const items: EvidenceReference[] = [];
  for (const entry of raw) {
    const parsed = parseEvidenceItem(entry);
    if (parsed !== null) {
      items.push(parsed);
    }
  }
  return items;
}

function parseSession(raw: unknown): ChatSession {
  if (!isRecord(raw)) {
    throw new Error("Invalid chat session payload.");
  }
  const id = readString(raw, "id");
  const title = readString(raw, "title", "New conversation");
  const createdAt = readString(raw, "created_at");
  const updatedAt = readString(raw, "updated_at");
  if (!id || !createdAt || !updatedAt) {
    throw new Error("Missing required fields in chat session.");
  }
  return {
    id,
    title,
    created_at: createdAt,
    updated_at: updatedAt,
  };
}

function parseMetadata(raw: unknown): ChatMessageMetadata {
  if (!isRecord(raw)) {
    return { missing_info: [], route_trace: [], tool_calls: [] };
  }
  return {
    missing_info: readStringArray(raw.missing_info),
    route_trace: readStringArray(raw.route_trace),
    tool_calls: readStringArray(raw.tool_calls),
  };
}

function parseMessage(raw: unknown): ChatMessage {
  if (!isRecord(raw)) {
    throw new Error("Invalid chat message payload.");
  }
  const id = readString(raw, "id");
  const sessionId = readString(raw, "session_id");
  const rawRole = readString(raw, "role");
  const role: ChatRole = rawRole === "assistant" ? "assistant" : "user";
  const createdAt = readString(raw, "created_at");
  if (!id || !sessionId || !createdAt) {
    throw new Error("Missing required fields in chat message.");
  }
  return {
    id,
    session_id: sessionId,
    role,
    content: readString(raw, "content"),
    evidence: parseEvidenceList(raw.evidence),
    metadata: parseMetadata(raw.metadata),
    created_at: createdAt,
  };
}

function validateSessionList(payload: unknown): ChatSession[] {
  if (!isRecord(payload) || !Array.isArray(payload.sessions)) {
    throw new Error("Invalid chat sessions response.");
  }
  return payload.sessions.map(parseSession);
}

function validateSessionDetail(payload: unknown): ChatSessionDetail {
  if (!isRecord(payload) || !Array.isArray(payload.messages)) {
    throw new Error("Invalid chat session detail response.");
  }
  return {
    session: parseSession(payload.session),
    messages: payload.messages.map(parseMessage),
  };
}

export function listChatSessions(): Promise<ChatSession[]> {
  return apiRequest<ChatSession[]>("/api/v1/chat/sessions", { method: "GET" }, validateSessionList);
}

export function createChatSession(title = "New conversation"): Promise<ChatSession> {
  return apiRequest<ChatSession>(
    "/api/v1/chat/sessions",
    {
      method: "POST",
      body: JSON.stringify({ title }),
    },
    parseSession,
  );
}

export function getChatSessionDetail(sessionId: string): Promise<ChatSessionDetail> {
  return apiRequest<ChatSessionDetail>(
    `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: "GET" },
    validateSessionDetail,
  );
}

export function deleteChatSession(sessionId: string): Promise<void> {
  return apiRequest<void>(
    `/api/v1/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: "DELETE" },
    () => undefined,
  );
}

function parseSseEventBlock(block: string): ChatStreamEvent | null {
  let eventName = "message";
  const dataLines: string[] = [];
  for (const rawLine of block.split(/\r?\n/)) {
    if (rawLine.startsWith("event:")) {
      eventName = rawLine.slice("event:".length).trim();
    } else if (rawLine.startsWith("data:")) {
      dataLines.push(rawLine.slice("data:".length).trim());
    }
  }
  if (dataLines.length === 0) {
    return null;
  }
  let parsed: unknown = null;
  try {
    parsed = JSON.parse(dataLines.join("\n"));
  } catch {
    return null;
  }
  if (!isRecord(parsed)) {
    return null;
  }

  if (eventName === "status") {
    const node = readString(parsed, "node");
    const fallbackMessage = node ? `Running ${node}...` : "Processing...";
    return {
      kind: "status",
      node,
      message: readString(parsed, "message", fallbackMessage),
    };
  }
  if (eventName === "tool_call") {
    return {
      kind: "tool_call",
      tool: readString(parsed, "tool"),
      status: readString(parsed, "status", "completed"),
    };
  }
  if (eventName === "evidence") {
    return {
      kind: "evidence",
      evidence: parseEvidenceList(parsed.evidence),
    };
  }
  if (eventName === "token") {
    return {
      kind: "token",
      delta: readString(parsed, "delta"),
    };
  }
  if (eventName === "done") {
    return {
      kind: "done",
      session_id: readString(parsed, "session_id"),
      answer: readString(parsed, "answer"),
      evidence: parseEvidenceList(parsed.evidence),
      missing_info: readStringArray(parsed.missing_info),
      route_trace: readStringArray(parsed.route_trace),
      tool_calls: readStringArray(parsed.tool_calls),
      message_id: readNullableString(parsed, "message_id"),
    };
  }
  if (eventName === "error") {
    return {
      kind: "error",
      code: readString(parsed, "code", "ASSISTANT_STREAM_FAILED"),
      detail: readString(parsed, "detail", "Assistant failed to process request."),
    };
  }
  return null;
}

export async function streamChatMessage(options: {
  sessionId: string;
  content: string;
  signal?: AbortSignal;
  onEvent: (event: ChatStreamEvent) => void;
}): Promise<void> {
  const response = await fetch(
    `/api/v1/chat/sessions/${encodeURIComponent(options.sessionId)}/messages`,
    {
      method: "POST",
      credentials: "include",
      headers: {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ content: options.content }),
      signal: options.signal,
    },
  );

  if (!response.ok) {
    const rawText = await response.text();
    let parsed: unknown = null;
    try {
      parsed = JSON.parse(rawText);
    } catch {
      parsed = null;
    }
    if (
      isRecord(parsed) &&
      typeof parsed.detail === "string" &&
      typeof parsed.code === "string" &&
      typeof parsed.status === "number"
    ) {
      throw new ApiProblemError({
        type: readString(parsed, "type", "about:blank"),
        title: readString(parsed, "title", "Request error"),
        status: parsed.status,
        detail: parsed.detail,
        code: parsed.code,
        trace_id: readString(parsed, "trace_id"),
      });
    }
    throw new ApiProblemError({
      type: "about:blank",
      title: "Request error",
      status: response.status,
      detail: `Chat stream failed with status ${response.status}.`,
      code: `HTTP_${response.status}`,
      trace_id: "",
    });
  }

  if (!response.body) {
    const fullText = await response.text();
    for (const block of fullText.split(/\r?\n\r?\n/)) {
      if (!block.trim()) {
        continue;
      }
      const ev = parseSseEventBlock(block);
      if (ev !== null) {
        options.onEvent(ev);
      }
    }
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (value) {
      buffer += decoder.decode(value, { stream: !done });
    }
    let sepIndex = buffer.search(/\r?\n\r?\n/);
    while (sepIndex !== -1) {
      const block = buffer.slice(0, sepIndex);
      const match = buffer.slice(sepIndex).match(/^\r?\n\r?\n/);
      const sepLen = match ? match[0].length : 2;
      buffer = buffer.slice(sepIndex + sepLen);
      if (block.trim()) {
        const ev = parseSseEventBlock(block);
        if (ev !== null) {
          options.onEvent(ev);
        }
      }
      sepIndex = buffer.search(/\r?\n\r?\n/);
    }
    if (done) {
      if (buffer.trim()) {
        const ev = parseSseEventBlock(buffer);
        if (ev !== null) {
          options.onEvent(ev);
        }
      }
      break;
    }
  }
}
