import { ApiProblemError, apiRequest } from "../../shared/api/client";
import type {
  ChatMessage,
  ChatMessageMetadata,
  ChatRole,
  ChatSession,
  ChatSessionDetail,
  ChatStreamEvent,
  CvDiffChangeType,
  CvGroundedSource,
  CvMatchEvidence,
  CvMatchGap,
  CvMatchSummary,
  CvSourceFormat,
  EvidenceReference,
  MasterCv,
  TailoredCv,
  TailoredCvDiffItem,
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

function parseSourceFormat(raw: string): CvSourceFormat {
  if (raw === "pdf" || raw === "text") {
    return raw;
  }
  return "markdown";
}

function parseDiffChangeType(raw: string): CvDiffChangeType {
  if (
    raw === "reworded" ||
    raw === "reordered" ||
    raw === "emphasized" ||
    raw === "condensed" ||
    raw === "added_confirmed"
  ) {
    return raw;
  }
  return "reworded";
}

function parseGroundedSource(raw: string): CvGroundedSource {
  return raw === "owner_confirmed" ? "owner_confirmed" : "master_cv";
}

function parseMasterCv(raw: unknown): MasterCv {
  if (!isRecord(raw)) {
    throw new Error("Invalid Master CV payload.");
  }
  const id = readString(raw, "id");
  const title = readString(raw, "title", "Master CV");
  const contentMarkdown = readString(raw, "content_markdown");
  const contentHash = readString(raw, "content_hash");
  const createdAt = readString(raw, "created_at");
  const updatedAt = readString(raw, "updated_at");
  if (!id || !contentMarkdown || !contentHash || !createdAt || !updatedAt) {
    throw new Error("Missing required fields in Master CV.");
  }
  return {
    id,
    title,
    content_markdown: contentMarkdown,
    source_format: parseSourceFormat(readString(raw, "source_format", "markdown")),
    source_filename: readNullableString(raw, "source_filename"),
    content_hash: contentHash,
    created_at: createdAt,
    updated_at: updatedAt,
  };
}

function parseMasterCvLookup(payload: unknown): MasterCv | null {
  if (!isRecord(payload)) {
    throw new Error("Invalid Master CV lookup payload.");
  }
  if (payload.master_cv === null || payload.master_cv === undefined) {
    return null;
  }
  return parseMasterCv(payload.master_cv);
}

function parseDiffItem(raw: unknown): TailoredCvDiffItem | null {
  if (!isRecord(raw)) {
    return null;
  }
  return {
    section: readString(raw, "section", "General"),
    change_type: parseDiffChangeType(readString(raw, "change_type", "reworded")),
    before: readString(raw, "before"),
    after: readString(raw, "after"),
    rationale: readString(raw, "rationale"),
    grounded_in: parseGroundedSource(readString(raw, "grounded_in", "master_cv")),
  };
}

function parseMatchSummary(raw: unknown): CvMatchSummary {
  if (!isRecord(raw)) {
    return { overall_score: 0, matched_requirements: [], gaps: [] };
  }
  const matched: CvMatchEvidence[] = [];
  if (Array.isArray(raw.matched_requirements)) {
    for (const item of raw.matched_requirements) {
      if (!isRecord(item)) {
        continue;
      }
      const req = readString(item, "requirement");
      const ev = readString(item, "cv_evidence");
      if (!req && !ev) {
        continue;
      }
      matched.push({
        requirement: req,
        cv_evidence: ev,
        match_strength: readString(item, "match_strength") === "partial" ? "partial" : "strong",
      });
    }
  }
  const gaps: CvMatchGap[] = [];
  if (Array.isArray(raw.gaps)) {
    for (const item of raw.gaps) {
      if (!isRecord(item)) {
        continue;
      }
      const req = readString(item, "requirement");
      if (!req) {
        continue;
      }
      gaps.push({
        requirement: req,
        reason: readString(item, "reason", "Not evidenced in Master CV."),
        suggestion: readString(item, "suggestion"),
      });
    }
  }
  return {
    overall_score: readNumber(raw, "overall_score", 0),
    matched_requirements: matched,
    gaps,
  };
}

function parseTailoredCv(raw: unknown): TailoredCv {
  if (!isRecord(raw)) {
    throw new Error("Invalid Tailored CV payload.");
  }
  const id = readString(raw, "id");
  const jobPostingId = readString(raw, "job_posting_id");
  const masterCvId = readString(raw, "master_cv_id");
  const masterCvHash = readString(raw, "master_cv_hash");
  const tailoredMarkdown = readString(raw, "tailored_markdown");
  if (!id || !jobPostingId || !masterCvId || !tailoredMarkdown) {
    throw new Error("Missing required fields in Tailored CV.");
  }
  const diffs: TailoredCvDiffItem[] = [];
  if (Array.isArray(raw.diffs)) {
    for (const entry of raw.diffs) {
      const parsedDiff = parseDiffItem(entry);
      if (parsedDiff !== null) {
        diffs.push(parsedDiff);
      }
    }
  }
  return {
    id,
    job_posting_id: jobPostingId,
    master_cv_id: masterCvId,
    master_cv_hash: masterCvHash,
    job_title: readString(raw, "job_title", "Job Posting"),
    company: readString(raw, "company", "Company"),
    tailored_markdown: tailoredMarkdown,
    diffs,
    match_summary: parseMatchSummary(raw.match_summary),
    confirmed_facts: readStringArray(raw.confirmed_facts),
    created_at: readNullableString(raw, "created_at"),
    updated_at: readNullableString(raw, "updated_at"),
  };
}

function validateTailoredCvList(payload: unknown): TailoredCv[] {
  if (!isRecord(payload) || !Array.isArray(payload.items)) {
    throw new Error("Invalid Tailored CV list response.");
  }
  return payload.items.map(parseTailoredCv);
}

export function getMasterCv(): Promise<MasterCv | null> {
  return apiRequest<MasterCv | null>("/api/v1/cv/master", { method: "GET" }, parseMasterCvLookup);
}

export function upsertMasterCv(payload: {
  title: string;
  content_markdown: string;
  source_format?: "markdown" | "text";
  source_filename?: string | null;
}): Promise<MasterCv> {
  return apiRequest<MasterCv>(
    "/api/v1/cv/master",
    {
      method: "PUT",
      body: JSON.stringify({
        title: payload.title,
        content_markdown: payload.content_markdown,
        source_format: payload.source_format ?? "markdown",
        source_filename: payload.source_filename ?? null,
      }),
    },
    parseMasterCv,
  );
}

export async function uploadMasterCvPdf(options: {
  file: File;
  title?: string;
}): Promise<MasterCv> {
  const form = new FormData();
  form.append("file", options.file);
  if (options.title && options.title.trim()) {
    form.append("title", options.title.trim());
  }
  const response = await fetch("/api/v1/cv/master/upload-pdf", {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json" },
    body: form,
  });
  const text = await response.text();
  let parsed: unknown = null;
  if (text.length > 0) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }
  if (!response.ok) {
    if (
      isRecord(parsed) &&
      typeof parsed.detail === "string" &&
      typeof parsed.code === "string" &&
      typeof parsed.status === "number"
    ) {
      throw new ApiProblemError({
        type: readString(parsed, "type", "about:blank"),
        title: readString(parsed, "title", "Upload failed"),
        status: parsed.status,
        detail: parsed.detail,
        code: parsed.code,
        trace_id: readString(parsed, "trace_id"),
      });
    }
    throw new ApiProblemError({
      type: "about:blank",
      title: "Upload failed",
      status: response.status,
      detail: `PDF upload failed with status ${response.status}.`,
      code: `HTTP_${response.status}`,
      trace_id: "",
    });
  }
  return parseMasterCv(parsed);
}

export function deleteMasterCv(): Promise<void> {
  return apiRequest<void>("/api/v1/cv/master", { method: "DELETE" }, () => undefined);
}

export function listTailoredCvs(jobPostingId?: string): Promise<TailoredCv[]> {
  const query = jobPostingId ? `?job_posting_id=${encodeURIComponent(jobPostingId)}` : "";
  return apiRequest<TailoredCv[]>(
    `/api/v1/cv/tailored${query}`,
    { method: "GET" },
    validateTailoredCvList,
  );
}

export function getTailoredCv(tailoredCvId: string): Promise<TailoredCv> {
  return apiRequest<TailoredCv>(
    `/api/v1/cv/tailored/${encodeURIComponent(tailoredCvId)}`,
    { method: "GET" },
    parseTailoredCv,
  );
}

export function deleteTailoredCv(tailoredCvId: string): Promise<void> {
  return apiRequest<void>(
    `/api/v1/cv/tailored/${encodeURIComponent(tailoredCvId)}`,
    { method: "DELETE" },
    () => undefined,
  );
}
