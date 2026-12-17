import {
  AlertTriangle,
  ArrowUpRight,
  ExternalLink,
  FileText,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  SendHorizontal,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { ApprovalRequestCard } from "./ApprovalRequestCard";
import { CvStudioPanel } from "./CvStudioPanel";
import { DraftPreviewCard } from "./DraftPreviewCard";
import type { EvidenceReference } from "./types";
import { useAssistantChat } from "./useAssistantChat";
import { useCvStudio } from "./useCvStudio";

export type WorkspaceTabTarget = "news" | "emails" | "jobs" | "assistant";

interface AssistantWorkspaceProps {
  errorMessage?: string | null;
  onNavigateTab: (tab: WorkspaceTabTarget) => void;
}

function toSafeExternalUrl(raw: string | null | undefined): string | null {
  if (!raw) {
    return null;
  }
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
  } catch {
    return null;
  }
  return null;
}

const STARTER_PROMPTS = [
  "Tóm tắt tin AI nổi bật hôm nay",
  "Tìm job AI Engineering và bookmark job phù hợp nhất",
  "Đánh giá CV Match của tôi với job Senior AI Engineer",
  "Anthropic Model Context Protocol (MCP) là gì?",
] as const;

function resolveTargetTab(item: EvidenceReference): "news" | "emails" | "jobs" | null {
  if (item.locator.startsWith("web:")) {
    return null;
  }
  const normalized = item.domain.toLowerCase();
  if (normalized === "news") {
    return "news";
  }
  if (normalized === "jobs") {
    return "jobs";
  }
  if (normalized === "email") {
    return "emails";
  }
  return null;
}

function getDomainBadgeLabel(item: EvidenceReference): string {
  if (item.locator.startsWith("web:")) {
    return "Web";
  }
  const normalized = item.domain.toLowerCase();
  if (normalized === "jobs") {
    return "Jobs";
  }
  if (normalized === "email") {
    return "Emails";
  }
  if (normalized === "cv") {
    return "CV";
  }
  return "News";
}

function getTabButtonLabel(tab: "news" | "emails" | "jobs"): string {
  if (tab === "jobs") {
    return "Open Jobs";
  }
  if (tab === "emails") {
    return "Open Emails";
  }
  return "Open Daily Brief";
}

export function AssistantWorkspace({
  errorMessage = null,
  onNavigateTab,
}: AssistantWorkspaceProps) {
  const {
    sessions,
    activeSessionId,
    messages,
    approvals,
    decidingApprovalId,
    gmailConnection,
    upgradingGmailWrite,
    selectedEvidence,
    isLoadingSessions,
    isLoadingDetail,
    isStreaming,
    streamingState,
    errorMessage: chatError,
    startNewSession,
    selectSession,
    removeSession,
    sendMessage,
    decideApproval,
    upgradeGmailWrite,
    inspectMessageEvidence,
  } = useAssistantChat();

  const [viewMode, setViewMode] = useState<"chat" | "cv">("chat");
  const cvStudio = useCvStudio(viewMode === "cv");
  const [draft, setDraft] = useState("");
  const combinedError = errorMessage ?? chatError;

  const lastMessage = messages[messages.length - 1];
  const { refreshTailoredCvs } = cvStudio;
  useEffect(() => {
    if (
      lastMessage &&
      lastMessage.role === "assistant" &&
      lastMessage.metadata.tool_calls.includes("tailor_cv_for_job")
    ) {
      void refreshTailoredCvs();
    }
  }, [lastMessage, refreshTailoredCvs]);

  const submitPrompt = (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || isStreaming) {
      return;
    }
    setDraft("");
    void sendMessage(trimmed);
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    submitPrompt(draft);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitPrompt(draft);
    }
  };

  return (
    <main
      id="main-content"
      className="flex-1 min-w-0 flex flex-col lg:h-full lg:overflow-hidden"
      style={{ backgroundColor: "var(--bg-canvas)" }}
    >
      {/* Top Bar */}
      <header
        className="flex flex-wrap items-center justify-between gap-3 px-6 py-4 border-b shrink-0"
        style={{
          borderColor: "var(--border-hairline)",
          backgroundColor: "var(--bg-surface)",
        }}
      >
        <div>
          <div className="flex items-center gap-2.5">
            <Sparkles size={18} aria-hidden="true" style={{ color: "var(--accent)" }} />
            <h1 className="font-editorial text-[24px] leading-tight font-medium">
              OmniBrief Assistant
            </h1>
          </div>
          <p className="text-[13px] mt-0.5" style={{ color: "var(--ink-muted)" }}>
            Grounded across AI News, Gmail, Job Scout, Master CV &amp; public web fallback
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="tablist"
            aria-label="Assistant view"
            className="inline-flex rounded-md border p-0.5"
            style={{
              backgroundColor: "var(--bg-rail)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === "chat"}
              onClick={() => setViewMode("chat")}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-[12px] font-medium cursor-pointer"
              style={
                viewMode === "chat"
                  ? { backgroundColor: "var(--bg-surface)", color: "var(--ink-primary)" }
                  : { backgroundColor: "transparent", color: "var(--ink-muted)" }
              }
            >
              <MessageSquare size={14} aria-hidden="true" />
              <span>Chat</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={viewMode === "cv"}
              onClick={() => setViewMode("cv")}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-[12px] font-medium cursor-pointer"
              style={
                viewMode === "cv"
                  ? { backgroundColor: "var(--bg-surface)", color: "var(--ink-primary)" }
                  : { backgroundColor: "transparent", color: "var(--ink-muted)" }
              }
            >
              <FileText size={14} aria-hidden="true" />
              <span>CV Studio</span>
            </button>
          </div>

          {viewMode === "chat" && gmailConnection?.status === "connected" && (
            gmailConnection.can_write ? (
              <span
                data-testid="assistant-gmail-write-badge"
                className="font-mono-tech text-[11px] px-2.5 py-1 rounded border"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--accent)",
                }}
              >
                Gmail Write Enabled
              </span>
            ) : (
              <button
                type="button"
                data-testid="assistant-upgrade-gmail-btn"
                onClick={() => void upgradeGmailWrite()}
                disabled={upgradingGmailWrite}
                className="ob-btn text-[12px] px-3 py-1.5 rounded border cursor-pointer disabled:opacity-60"
                style={{
                  backgroundColor: "var(--bg-elevated)",
                  borderColor: "var(--accent)",
                  color: "var(--ink-primary)",
                }}
              >
                {upgradingGmailWrite ? "Upgrading Gmail..." : "Upgrade Gmail OAuth"}
              </button>
            )
          )}

          {viewMode === "chat" && (
            <button
              type="button"
              onClick={() => void startNewSession("New conversation")}
              disabled={isStreaming}
              className="ob-btn ob-btn-primary text-[13px] px-3.5 py-2"
            >
              <MessageSquarePlus size={15} aria-hidden="true" />
              <span>New chat</span>
            </button>
          )}
        </div>
      </header>

      {combinedError && (
        <div
          role="alert"
          className="mx-6 mt-3 px-4 py-2.5 rounded-md border flex items-center gap-2 text-[13px]"
          style={{
            backgroundColor: "var(--danger-soft)",
            borderColor: "var(--danger)",
            color: "var(--ink-primary)",
          }}
        >
          <AlertTriangle size={16} aria-hidden="true" style={{ color: "var(--danger)" }} />
          <span>{combinedError}</span>
        </div>
      )}

      {/* Main Body: Chat 3-Column or CV Studio */}
      {viewMode === "cv" ? (
        <CvStudioPanel
          masterCv={cvStudio.masterCv}
          tailoredCvs={cvStudio.tailoredCvs}
          selectedTailored={cvStudio.selectedTailored}
          isLoading={cvStudio.isLoading}
          isSaving={cvStudio.isSaving}
          isUploadingPdf={cvStudio.isUploadingPdf}
          statusMessage={cvStudio.statusMessage}
          errorMessage={cvStudio.errorMessage}
          onSelectTailored={cvStudio.setSelectedTailoredId}
          onSaveMasterCv={cvStudio.saveMasterCvText}
          onUploadPdf={cvStudio.uploadPdf}
          onDeleteMasterCv={cvStudio.removeMasterCv}
          onDeleteTailoredCv={cvStudio.removeTailoredCv}
          onAskMatchInChat={() => {
            setViewMode("chat");
            setDraft("Đánh giá CV Match của tôi với job Senior AI Engineer");
          }}
        />
      ) : (
        <div className="flex-1 min-h-0 flex flex-col lg:flex-row">
        {/* Session History Column */}
        <section
          aria-label="Chat sessions"
          className="w-full lg:w-[240px] shrink-0 border-b lg:border-b-0 lg:border-r p-3 overflow-y-auto"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-rail)",
          }}
        >
          <p
            className="text-[11px] font-medium uppercase tracking-wider px-2 mb-2"
            style={{ color: "var(--ink-muted)" }}
          >
            Conversations
          </p>

          {isLoadingSessions ? (
            <p className="text-[13px] px-2 py-2" style={{ color: "var(--ink-muted)" }}>
              Loading sessions...
            </p>
          ) : sessions.length === 0 ? (
            <p className="text-[13px] px-2 py-2" style={{ color: "var(--ink-muted)" }}>
              No conversations yet. Send a question to start.
            </p>
          ) : (
            <ul className="space-y-1 list-none p-0 m-0">
              {sessions.map((session) => {
                const isSelected = session.id === activeSessionId;
                return (
                  <li key={session.id} className="group flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => selectSession(session.id)}
                      aria-current={isSelected ? "true" : undefined}
                      className="flex-1 min-w-0 text-left px-2.5 py-2 rounded-md border text-[13px] truncate cursor-pointer transition-colors"
                      style={
                        isSelected
                          ? {
                              backgroundColor: "var(--accent-soft)",
                              borderColor: "var(--border-hairline)",
                              color: "var(--ink-primary)",
                            }
                          : {
                              backgroundColor: "transparent",
                              borderColor: "transparent",
                              color: "var(--ink-secondary)",
                            }
                      }
                      title={session.title}
                    >
                      {session.title}
                    </button>
                    <button
                      type="button"
                      onClick={() => void removeSession(session.id)}
                      aria-label={`Delete conversation ${session.title}`}
                      className="p-1.5 rounded-md opacity-70 hover:opacity-100 cursor-pointer"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      <Trash2 size={14} aria-hidden="true" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        {/* Conversation Transcript & Composer */}
        <section
          aria-label="Conversation"
          className="flex-1 min-w-0 flex flex-col min-h-[380px] lg:min-h-0"
        >
          <div className="flex-1 overflow-y-auto px-6 py-5 space-y-4">
            {isLoadingDetail ? (
              <div className="flex items-center gap-2 text-[14px]" style={{ color: "var(--ink-muted)" }}>
                <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                <span>Loading messages...</span>
              </div>
            ) : messages.length === 0 && !streamingState ? (
              <div className="max-w-2xl mx-auto py-8 space-y-5">
                <div>
                  <h2 className="font-editorial text-[20px] font-medium">
                    Ask across your OmniBrief workspace
                  </h2>
                  <p className="text-[14px] mt-1" style={{ color: "var(--ink-secondary)" }}>
                    Every factual answer cites its source chunk, synced article, email, job posting,
                    or public web fallback.
                  </p>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {STARTER_PROMPTS.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      onClick={() => submitPrompt(prompt)}
                      className="text-left p-3 rounded-lg border text-[13px] leading-snug cursor-pointer transition-colors hover:border-[var(--border-strong)]"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-primary)",
                      }}
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="max-w-3xl mx-auto space-y-4">
                {messages.map((msg) => {
                  const isUser = msg.role === "user";
                  return (
                    <article
                      key={msg.id}
                      data-testid={`chat-message-${msg.role}`}
                      className={`rounded-lg border px-4 py-3 ${
                        isUser ? "ml-auto max-w-[85%]" : "mr-auto max-w-full"
                      }`}
                      style={
                        isUser
                          ? {
                              backgroundColor: "var(--accent-soft)",
                              borderColor: "var(--border-hairline)",
                            }
                          : {
                              backgroundColor: "var(--bg-surface)",
                              borderColor: "var(--border-hairline)",
                            }
                      }
                    >
                      <div className="flex items-center justify-between gap-2 mb-1.5">
                        <span
                          className="font-mono-tech text-[11px] uppercase tracking-wider"
                          style={{ color: "var(--ink-muted)" }}
                        >
                          {isUser ? "Owner" : "Assistant"}
                        </span>

                        {!isUser && msg.evidence.length > 0 && (
                          <button
                            type="button"
                            onClick={() => inspectMessageEvidence(msg.evidence)}
                            className="font-mono-tech text-[11px] px-2 py-0.5 rounded border cursor-pointer"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                              color: "var(--accent)",
                            }}
                          >
                            {msg.evidence.length} source{msg.evidence.length === 1 ? "" : "s"}
                          </button>
                        )}
                      </div>

                      <div className="text-[14px] leading-relaxed whitespace-pre-wrap break-words">
                        {msg.content}
                      </div>

                      {!isUser &&
                        msg.metadata.draft_previews &&
                        msg.metadata.draft_previews.length > 0 && (
                          <div className="space-y-2.5">
                            {msg.metadata.draft_previews.map((prevItem, idx) => (
                              <DraftPreviewCard
                                key={`${prevItem.draft_id}-${prevItem.base_version}-${idx}`}
                                preview={prevItem}
                              />
                            ))}
                          </div>
                        )}

                      {!isUser &&
                        (msg.metadata.tool_calls.length > 0 ||
                          msg.metadata.missing_info.length > 0) && (
                          <div className="mt-2.5 pt-2 border-t flex flex-wrap gap-1.5" style={{ borderColor: "var(--border-hairline)" }}>
                            {msg.metadata.tool_calls.map((toolName, idx) => (
                              <span
                                key={`${toolName}-${idx}`}
                                className="font-mono-tech text-[11px] px-2 py-0.5 rounded"
                                style={{
                                  backgroundColor: "var(--bg-elevated)",
                                  color: "var(--ink-secondary)",
                                }}
                              >
                                tool: {toolName}
                              </span>
                            ))}
                            {msg.metadata.missing_info.map((note, idx) => (
                              <span
                                key={`missing-${idx}`}
                                className="text-[11px] px-2 py-0.5 rounded"
                                style={{
                                  backgroundColor: "var(--danger-soft)",
                                  color: "var(--ink-primary)",
                                }}
                              >
                                {note}
                              </span>
                            ))}
                          </div>
                        )}
                    </article>
                  );
                })}

                {streamingState && (
                  <article
                    data-testid="chat-streaming-card"
                    className="rounded-lg border px-4 py-3"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-strong)",
                    }}
                  >
                    <div className="flex flex-wrap items-center gap-2 mb-2">
                      <Loader2
                        size={14}
                        className="animate-spin"
                        aria-hidden="true"
                        style={{ color: "var(--accent)" }}
                      />
                      <span className="text-[12px] font-medium" style={{ color: "var(--ink-secondary)" }}>
                        {streamingState.statusText}
                      </span>
                      {streamingState.activeTool && (
                        <span
                          className="font-mono-tech text-[11px] px-2 py-0.5 rounded"
                          style={{
                            backgroundColor: "var(--accent-soft)",
                            color: "var(--accent)",
                          }}
                        >
                          {streamingState.activeTool}
                        </span>
                      )}
                    </div>
                    {streamingState.answer && (
                      <div className="text-[14px] leading-relaxed whitespace-pre-wrap break-words">
                        {streamingState.answer}
                      </div>
                    )}
                    {streamingState.draftPreviews.length > 0 && (
                      <div className="space-y-2.5">
                        {streamingState.draftPreviews.map((prevItem, idx) => (
                          <DraftPreviewCard
                            key={`stream-${prevItem.draft_id}-${prevItem.base_version}-${idx}`}
                            preview={prevItem}
                          />
                        ))}
                      </div>
                    )}
                  </article>
                )}

                {approvals.length > 0 && (
                  <div className="space-y-2.5" data-testid="assistant-approvals-list">
                    {approvals.map((approval) => (
                      <ApprovalRequestCard
                        key={approval.id}
                        approval={approval}
                        submitting={decidingApprovalId === approval.id}
                        onDecide={(id, decision, expectedHash) => {
                          void decideApproval(id, decision, expectedHash);
                        }}
                      />
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Prompt Composer */}
          <form
            onSubmit={handleSubmit}
            className="p-4 border-t shrink-0"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-surface)",
            }}
          >
            <div className="max-w-3xl mx-auto flex items-end gap-2.5">
              <textarea
                aria-label="Ask OmniBrief Assistant"
                placeholder="Ask about AI News, Gmail, Jobs, or bookmark a role..."
                rows={2}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={handleKeyDown}
                disabled={isStreaming}
                className="flex-1 resize-none rounded-md border px-3 py-2 text-[14px] focus:outline-none"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-strong)",
                  color: "var(--ink-primary)",
                }}
              />
              <button
                type="submit"
                disabled={isStreaming || draft.trim().length === 0}
                aria-label="Send message"
                className="ob-btn ob-btn-primary min-h-[42px] px-4 text-[13px]"
              >
                <SendHorizontal size={15} aria-hidden="true" />
                <span>Send</span>
              </button>
            </div>
          </form>
        </section>

        {/* Evidence / Citations Rail */}
        <aside
          aria-label="Evidence sources"
          data-testid="assistant-evidence-panel"
          className="w-full lg:w-[300px] shrink-0 border-t lg:border-t-0 lg:border-l p-4 overflow-y-auto"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-rail)",
          }}
        >
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-[12px] font-medium uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
              Evidence &amp; Citations
            </h2>
            <span className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
              {selectedEvidence.length}
            </span>
          </div>

          {selectedEvidence.length === 0 ? (
            <p className="text-[13px] leading-relaxed" style={{ color: "var(--ink-muted)" }}>
              Citations from News, Emails, Jobs, and Tavily web fallback appear here for verification.
            </p>
          ) : (
            <ul className="space-y-2.5 list-none p-0 m-0">
              {selectedEvidence.map((item, idx) => {
                const targetTab = resolveTargetTab(item);
                const badgeLabel = getDomainBadgeLabel(item);
                const safeExternalUrl = toSafeExternalUrl(item.canonical_url);
                return (
                  <li
                    key={`${item.content_hash || item.source_id}-${idx}`}
                    data-testid="evidence-card"
                    className="rounded-md border p-3 space-y-1.5"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span
                        className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          color: "var(--accent)",
                        }}
                      >
                        [{idx + 1}] {badgeLabel}
                      </span>
                      {item.locator && (
                        <span
                          className="font-mono-tech text-[11px] truncate max-w-[140px]"
                          style={{ color: "var(--ink-muted)" }}
                          title={item.locator}
                        >
                          {item.locator}
                        </span>
                      )}
                    </div>

                    <p className="text-[13px] font-medium leading-snug">{item.title}</p>

                    {item.excerpt && (
                      <p className="text-[12px] line-clamp-3 leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
                        {item.excerpt}
                      </p>
                    )}

                    <div className="pt-1 flex flex-wrap items-center gap-2">
                      {item.domain.toLowerCase() === "cv" && (
                        <button
                          type="button"
                          onClick={() => setViewMode("cv")}
                          className="inline-flex items-center gap-1 text-[12px] font-medium cursor-pointer"
                          style={{ color: "var(--accent)" }}
                        >
                          <span>Open CV Studio</span>
                          <ArrowUpRight size={13} aria-hidden="true" />
                        </button>
                      )}
                      {targetTab && (
                        <button
                          type="button"
                          onClick={() => onNavigateTab(targetTab)}
                          className="inline-flex items-center gap-1 text-[12px] font-medium cursor-pointer"
                          style={{ color: "var(--accent)" }}
                        >
                          <span>{getTabButtonLabel(targetTab)}</span>
                          <ArrowUpRight size={13} aria-hidden="true" />
                        </button>
                      )}
                      {safeExternalUrl && (
                        <a
                          href={safeExternalUrl}
                          target="_blank"
                          rel="noreferrer noopener"
                          className="inline-flex items-center gap-1 text-[12px] font-medium"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          <span>Open source</span>
                          <ExternalLink size={12} aria-hidden="true" />
                        </a>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </aside>
        </div>
      )}
    </main>
  );
}
