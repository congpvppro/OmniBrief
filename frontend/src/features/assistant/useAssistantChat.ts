import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import { fetchEmailConnection, upgradeGmailOAuth } from "../email/api";
import type { EmailConnection } from "../email/types";
import {
  createChatSession,
  decideChatApproval,
  deleteChatSession,
  getChatSessionDetail,
  listChatApprovals,
  listChatSessions,
  streamChatMessage,
} from "./api";
import type {
  ApprovalInterruptPayload,
  ChatMessage,
  ChatSession,
  DraftUpdatePreview,
  EvidenceReference,
  PendingApproval,
} from "./types";

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) {
    return err.problem.detail;
  }
  if (err instanceof Error && err.message.trim().length > 0) {
    return err.message;
  }
  return fallback;
}

export interface StreamingTurnState {
  statusText: string;
  activeTool: string | null;
  answer: string;
  evidence: EvidenceReference[];
  routeTrace: string[];
  missingInfo: string[];
  draftPreviews: DraftUpdatePreview[];
  pendingApproval: ApprovalInterruptPayload | null;
}

function interruptToPendingApproval(payload: ApprovalInterruptPayload): PendingApproval {
  const nowIso = new Date().toISOString();
  return {
    id: payload.approval_id,
    session_id: payload.session_id,
    tool_name: payload.tool_name,
    args_hash: payload.args_hash,
    preview: payload.preview,
    target_version: payload.target_version,
    status: payload.status,
    expires_at: payload.expires_at,
    decided_at: null,
    executed_at: null,
    execution_result: null,
    error_detail: null,
    created_at: nowIso,
    updated_at: nowIso,
  };
}

function upsertApproval(
  existing: PendingApproval[],
  incoming: PendingApproval,
): PendingApproval[] {
  const index = existing.findIndex((item) => item.id === incoming.id);
  if (index === -1) {
    return [...existing, incoming];
  }
  const next = [...existing];
  next[index] = incoming;
  return next;
}

export function useAssistantChat() {
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);
  const [decidingApprovalId, setDecidingApprovalId] = useState<string | null>(null);
  const [gmailConnection, setGmailConnection] = useState<EmailConnection | null>(null);
  const [upgradingGmailWrite, setUpgradingGmailWrite] = useState(false);
  const [selectedEvidence, setSelectedEvidence] = useState<EvidenceReference[]>([]);
  const [isLoadingSessions, setIsLoadingSessions] = useState(true);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamingState, setStreamingState] = useState<StreamingTurnState | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const skipDetailLoadIdRef = useRef<string | null>(null);

  const loadSessions = useCallback(async (preferredSessionId?: string | null) => {
    setIsLoadingSessions(true);
    try {
      const rows = await listChatSessions();
      setSessions(rows);
      if (preferredSessionId) {
        setActiveSessionId(preferredSessionId);
      } else if (rows.length > 0) {
        setActiveSessionId((prev) =>
          prev && rows.some((item) => item.id === prev) ? prev : rows[0].id,
        );
      } else {
        setActiveSessionId(null);
      }
      setErrorMessage(null);
    } catch (err) {
      setErrorMessage(extractErrorMessage(err, "Unable to load chat sessions."));
    } finally {
      setIsLoadingSessions(false);
    }
  }, []);

  const loadSessionMessages = useCallback(async (sessionId: string) => {
    setIsLoadingDetail(true);
    try {
      const detail = await getChatSessionDetail(sessionId);
      setMessages(detail.messages);
      const lastWithEvidence = [...detail.messages]
        .reverse()
        .find((msg) => msg.role === "assistant" && msg.evidence.length > 0);
      setSelectedEvidence(lastWithEvidence ? lastWithEvidence.evidence : []);
      try {
        const sessionApprovals = await listChatApprovals(sessionId);
        setApprovals(sessionApprovals);
      } catch {
        setApprovals([]);
      }
      setErrorMessage(null);
    } catch (err) {
      setErrorMessage(extractErrorMessage(err, "Unable to load conversation history."));
    } finally {
      setIsLoadingDetail(false);
    }
  }, []);

  const refreshGmailConnection = useCallback(async () => {
    try {
      const conn = await fetchEmailConnection();
      setGmailConnection(conn);
    } catch {
      // Optional status indicator in chat workspace; do not block chat on load failure.
    }
  }, []);

  useEffect(() => {
    void loadSessions();
    void refreshGmailConnection();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadSessions, refreshGmailConnection]);

  useEffect(() => {
    if (!activeSessionId) {
      setMessages([]);
      setApprovals([]);
      setSelectedEvidence([]);
      return;
    }
    if (skipDetailLoadIdRef.current === activeSessionId) {
      skipDetailLoadIdRef.current = null;
      return;
    }
    void loadSessionMessages(activeSessionId);
  }, [activeSessionId, loadSessionMessages]);

  const startNewSession = useCallback(async (title = "New conversation") => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setIsStreaming(false);
    setStreamingState(null);
    try {
      const created = await createChatSession(title);
      skipDetailLoadIdRef.current = created.id;
      setSessions((prev) => [created, ...prev]);
      setActiveSessionId(created.id);
      setMessages([]);
      setApprovals([]);
      setSelectedEvidence([]);
      setErrorMessage(null);
      return created;
    } catch (err) {
      setErrorMessage(extractErrorMessage(err, "Unable to create chat session."));
      return null;
    }
  }, []);

  const selectSession = useCallback((sessionId: string) => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setIsStreaming(false);
    setStreamingState(null);
    setActiveSessionId(sessionId);
  }, []);

  const removeSession = useCallback(
    async (sessionId: string) => {
      try {
        await deleteChatSession(sessionId);
        const remaining = sessions.filter((item) => item.id !== sessionId);
        setSessions(remaining);
        if (activeSessionId === sessionId) {
          setActiveSessionId(remaining.length > 0 ? remaining[0].id : null);
          setMessages([]);
          setApprovals([]);
          setSelectedEvidence([]);
        }
        setErrorMessage(null);
      } catch (err) {
        setErrorMessage(extractErrorMessage(err, "Unable to delete chat session."));
      }
    },
    [activeSessionId, sessions],
  );

  const sendMessage = useCallback(
    async (rawText: string) => {
      const text = rawText.trim();
      if (!text || isStreaming) {
        return;
      }

      let targetSessionId = activeSessionId;
      if (!targetSessionId) {
        const created = await startNewSession("New conversation");
        if (!created) {
          return;
        }
        targetSessionId = created.id;
      }

      const nowIso = new Date().toISOString();
      const optimisticUser: ChatMessage = {
        id: `temp-user-${Date.now()}`,
        session_id: targetSessionId,
        role: "user",
        content: text,
        evidence: [],
        metadata: { missing_info: [], route_trace: [], tool_calls: [] },
        created_at: nowIso,
      };
      setMessages((prev) => [...prev, optimisticUser]);
      setErrorMessage(null);
      setIsStreaming(true);
      setStreamingState({
        statusText: "Routing question...",
        activeTool: null,
        answer: "",
        evidence: [],
        routeTrace: [],
        missingInfo: [],
        draftPreviews: [],
        pendingApproval: null,
      });

      const controller = new AbortController();
      abortRef.current = controller;

      let completed = false;
      try {
        await streamChatMessage({
          sessionId: targetSessionId,
          content: text,
          signal: controller.signal,
          onEvent: (event) => {
            if (event.kind === "status") {
              setStreamingState((prev) =>
                prev ? { ...prev, statusText: event.message } : prev,
              );
            } else if (event.kind === "tool_call") {
              setStreamingState((prev) =>
                prev
                  ? {
                      ...prev,
                      activeTool: event.tool,
                      statusText: `Running ${event.tool}...`,
                    }
                  : prev,
              );
            } else if (event.kind === "draft_preview") {
              setStreamingState((prev) =>
                prev
                  ? { ...prev, draftPreviews: [...prev.draftPreviews, event.preview] }
                  : prev,
              );
            } else if (event.kind === "approval_required") {
              setStreamingState((prev) =>
                prev ? { ...prev, pendingApproval: event.approval } : prev,
              );
              const pending = interruptToPendingApproval(event.approval);
              setApprovals((prev) => upsertApproval(prev, pending));
            } else if (event.kind === "evidence") {
              setSelectedEvidence(event.evidence);
              setStreamingState((prev) =>
                prev ? { ...prev, evidence: event.evidence } : prev,
              );
            } else if (event.kind === "token") {
              setStreamingState((prev) =>
                prev ? { ...prev, answer: prev.answer + event.delta } : prev,
              );
            } else if (event.kind === "done") {
              completed = true;
              const assistantMsg: ChatMessage = {
                id: event.message_id ?? `assistant-${Date.now()}`,
                session_id: targetSessionId,
                role: "assistant",
                content: event.answer,
                evidence: event.evidence,
                metadata: {
                  missing_info: event.missing_info,
                  route_trace: event.route_trace,
                  tool_calls: event.tool_calls,
                  draft_previews: event.draft_previews,
                  pending_approval: event.pending_approval,
                },
                created_at: new Date().toISOString(),
              };
              setMessages((prev) => [...prev, assistantMsg]);
              if (event.pending_approval) {
                const pending = interruptToPendingApproval(event.pending_approval);
                setApprovals((prev) => upsertApproval(prev, pending));
              }
              setSelectedEvidence(event.evidence);
              setStreamingState(null);
            } else if (event.kind === "error") {
              setErrorMessage(event.detail);
            }
          },
        });

        if (completed) {
          const refreshed = await listChatSessions();
          setSessions(refreshed);
          try {
            const refreshedApprovals = await listChatApprovals(targetSessionId);
            setApprovals(refreshedApprovals);
          } catch {
            // Keep locally upserted approvals if listing fails.
          }
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setErrorMessage(extractErrorMessage(err, "Assistant stream failed."));
        }
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
        }
        setIsStreaming(false);
        setStreamingState(null);
      }
    },
    [activeSessionId, isStreaming, startNewSession],
  );

  const decideApproval = useCallback(
    async (
      approvalId: string,
      decision: "approve" | "reject",
      expectedArgsHash: string,
      reason = "",
    ) => {
      setDecidingApprovalId(approvalId);
      setErrorMessage(null);
      try {
        const result = await decideChatApproval({
          approvalId,
          decision,
          reason,
          expectedArgsHash,
        });
        setApprovals((prev) => upsertApproval(prev, result.approval));
        const assistantMessage = result.assistant_message;
        if (assistantMessage) {
          setMessages((prev) => {
            if (prev.some((item) => item.id === assistantMessage.id)) {
              return prev;
            }
            return [...prev, assistantMessage];
          });
          if (assistantMessage.evidence.length > 0) {
            setSelectedEvidence(assistantMessage.evidence);
          }
        }
        return result;
      } catch (err) {
        setErrorMessage(extractErrorMessage(err, "Unable to submit approval decision."));
        if (activeSessionId) {
          try {
            const refreshedApprovals = await listChatApprovals(activeSessionId);
            setApprovals(refreshedApprovals);
          } catch {
            // Preserve current UI state.
          }
        }
        return null;
      } finally {
        setDecidingApprovalId(null);
      }
    },
    [activeSessionId],
  );

  const upgradeGmailWrite = useCallback(async () => {
    setUpgradingGmailWrite(true);
    setErrorMessage(null);
    try {
      const { authorize_url } = await upgradeGmailOAuth();
      window.location.assign(authorize_url);
    } catch (err) {
      setErrorMessage(extractErrorMessage(err, "Unable to start Gmail write OAuth upgrade."));
      setUpgradingGmailWrite(false);
    }
  }, []);

  const inspectMessageEvidence = useCallback((evidence: EvidenceReference[]) => {
    setSelectedEvidence(evidence);
  }, []);

  return {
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
    errorMessage,
    startNewSession,
    selectSession,
    removeSession,
    sendMessage,
    decideApproval,
    upgradeGmailWrite,
    refreshGmailConnection,
    inspectMessageEvidence,
  };
}
