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

export type CvSourceFormat = "markdown" | "text" | "pdf";
export type CvDiffChangeType =
  | "reworded"
  | "reordered"
  | "emphasized"
  | "condensed"
  | "added_confirmed";
export type CvGroundedSource = "master_cv" | "owner_confirmed";

export interface MasterCv {
  id: string;
  title: string;
  content_markdown: string;
  source_format: CvSourceFormat;
  source_filename: string | null;
  content_hash: string;
  created_at: string;
  updated_at: string;
}

export interface TailoredCvDiffItem {
  section: string;
  change_type: CvDiffChangeType;
  before: string;
  after: string;
  rationale: string;
  grounded_in: CvGroundedSource;
}

export interface CvMatchEvidence {
  requirement: string;
  cv_evidence: string;
  match_strength: "strong" | "partial";
}

export interface CvMatchGap {
  requirement: string;
  reason: string;
  suggestion: string;
}

export interface CvMatchSummary {
  overall_score: number;
  matched_requirements: CvMatchEvidence[];
  gaps: CvMatchGap[];
}

export interface TailoredCv {
  id: string;
  job_posting_id: string;
  master_cv_id: string;
  master_cv_hash: string;
  job_title: string;
  company: string;
  tailored_markdown: string;
  diffs: TailoredCvDiffItem[];
  match_summary: CvMatchSummary;
  confirmed_facts: string[];
  created_at: string | null;
  updated_at: string | null;
}
