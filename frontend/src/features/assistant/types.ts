export type ChatRole = "user" | "assistant";

export interface EvidenceReference {
  domain: string;
  source_id: string;
  title: string;
  locator: string;
  content_hash: string;
  canonical_url: string | null;
  score: number;
  excerpt: string;
  published_at: string | null;
}

export interface ChatMessageMetadata {
  missing_info: string[];
  route_trace: string[];
  tool_calls: string[];
}

export interface ChatSession {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  id: string;
  session_id: string;
  role: ChatRole;
  content: string;
  evidence: EvidenceReference[];
  metadata: ChatMessageMetadata;
  created_at: string;
}

export interface ChatSessionDetail {
  session: ChatSession;
  messages: ChatMessage[];
}

export type ChatStreamEvent =
  | {
      kind: "status";
      node: string;
      message: string;
    }
  | {
      kind: "tool_call";
      tool: string;
      status: string;
    }
  | {
      kind: "evidence";
      evidence: EvidenceReference[];
    }
  | {
      kind: "token";
      delta: string;
    }
  | {
      kind: "done";
      session_id: string;
      answer: string;
      evidence: EvidenceReference[];
      missing_info: string[];
      route_trace: string[];
      tool_calls: string[];
      message_id: string | null;
    }
  | {
      kind: "error";
      code: string;
      detail: string;
    };
