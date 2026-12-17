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

export interface DraftUpdatePreview {
  draft_id: string;
  thread_id: string | null;
  base_version: string;
  to_emails: string[];
  cc_emails: string[];
  bcc_emails: string[];
  current_subject: string;
  proposed_subject: string;
  current_body: string;
  proposed_body: string;
}

export interface GmailDraftSnapshot {
  draft_id: string;
  message_id: string;
  thread_id: string | null;
  to_emails: string[];
  cc_emails: string[];
  bcc_emails: string[];
  subject: string;
  body_text: string;
  version_token: string;
  updated_at: string;
}

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "expired"
  | "executed"
  | "failed";

export interface ApprovalPreview {
  action_label?: string;
  draft_id?: string | null;
  draft_version?: string | null;
  thread_id?: string | null;
  to_emails?: string[];
  cc_emails?: string[];
  bcc_emails?: string[];
  subject?: string;
  body_preview?: string;
  attachments?: string[];
  email_id?: string;
  gmail_message_id?: string;
  from_name?: string;
  from_email?: string;
  received_at?: string;
  reason?: string;
  trash_only?: boolean;
  permanent_delete_forbidden?: boolean;
  [key: string]: unknown;
}

export interface PendingApproval {
  id: string;
  session_id: string;
  tool_name: "send_email" | "delete_email" | string;
  args_hash: string;
  preview: ApprovalPreview;
  target_version: string | null;
  status: ApprovalStatus;
  expires_at: string;
  decided_at: string | null;
  executed_at: string | null;
  execution_result: Record<string, unknown> | null;
  error_detail: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApprovalInterruptPayload {
  approval_id: string;
  session_id: string;
  tool_name: "send_email" | "delete_email" | string;
  status: ApprovalStatus;
  args_hash: string;
  target_version: string | null;
  preview: ApprovalPreview;
  expires_at: string;
}

export interface ChatMessageMetadata {
  missing_info: string[];
  route_trace: string[];
  tool_calls: string[];
  pending_approval?: ApprovalInterruptPayload | null;
  draft_previews?: DraftUpdatePreview[];
  approval_id?: string;
  approval_status?: string;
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

export interface ApprovalDecisionResponse {
  approval: PendingApproval;
  assistant_message: ChatMessage | null;
  idempotent_replay: boolean;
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
      kind: "draft_preview";
      preview: DraftUpdatePreview;
    }
  | {
      kind: "approval_required";
      approval: ApprovalInterruptPayload;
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
      draft_previews: DraftUpdatePreview[];
      pending_approval: ApprovalInterruptPayload | null;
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
