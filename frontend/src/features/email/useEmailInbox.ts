import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  fetchEmailDetail,
  fetchEmails,
  fetchEmailStats,
  fetchLatestEmailSync,
  markEmailRead,
  markTrayAllHandled,
  startEmailTriage,
  submitEmailFeedback,
  triggerEmailSync,
} from "./api";
import type {
  EmailConnectionStatus,
  EmailDetail,
  EmailItem,
  EmailStats,
  EmailSyncMode,
  EmailSyncRun,
  EmailTopic,
  EmailTray,
  EmailTrayTab,
} from "./types";
import { EMAIL_TRAY_LABELS } from "./types";

const DEFAULT_PAGE_LIMIT = 50;
const SYNC_POLL_INTERVAL_MS = 1000;
const TRIAGE_POLL_INTERVAL_MS = 900;

export interface EmailUndoToast {
  message: string;
  emailIds: string[];
}

function toErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiProblemError) {
    return error.problem.detail;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return fallback;
}

interface UseEmailInboxOptions {
  connectionStatus: EmailConnectionStatus | undefined;
  onConnectionRefresh: () => Promise<void>;
}

function buildFetchQueryParams(
  tab: EmailTrayTab,
  topic: EmailTopic | null,
  query: string,
  offset: number,
) {
  return {
    tray: tab === "done" ? undefined : tab,
    topic,
    handledOnly: tab === "done",
    query,
    limit: DEFAULT_PAGE_LIMIT,
    offset,
  };
}

export function useEmailInbox({
  connectionStatus,
  onConnectionRefresh,
}: UseEmailInboxOptions) {
  const [emails, setEmails] = useState<EmailItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [activeTab, setActiveTabState] = useState<EmailTrayTab>("all");
  const [activeTopic, setActiveTopicState] = useState<EmailTopic | null>(null);
  const [searchQuery, setSearchQueryState] = useState("");
  const [latestRun, setLatestRun] = useState<EmailSyncRun | null>(null);
  const [stats, setStats] = useState<EmailStats | null>(null);
  const [selectedEmailId, setSelectedEmailId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<EmailDetail | null>(null);
  const [isLoadingList, setIsLoadingList] = useState(false);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [isSyncSubmitting, setIsSyncSubmitting] = useState(false);
  const [isStartingTriage, setIsStartingTriage] = useState(false);
  const [isMutating, setIsMutating] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [undoToast, setUndoToast] = useState<EmailUndoToast | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const detailAbortRef = useRef<AbortController | null>(null);
  const emailsRef = useRef(emails);
  emailsRef.current = emails;
  const offsetRef = useRef(offset);
  offsetRef.current = offset;
  const activeTabRef = useRef(activeTab);
  activeTabRef.current = activeTab;
  const activeTopicRef = useRef(activeTopic);
  activeTopicRef.current = activeTopic;
  const searchQueryRef = useRef(searchQuery);
  searchQueryRef.current = searchQuery;
  const lastClassifiedRef = useRef(0);

  const canLoadInbox = connectionStatus === "connected" || connectionStatus === "needs_reauth";
  const isSyncing = isSyncSubmitting || latestRun?.status === "running";
  const isTriaging = Boolean(stats?.triage.active);

  const setActiveTab = useCallback((tab: EmailTrayTab) => {
    setActiveTabState(tab);
    setOffset(0);
  }, []);

  const setActiveTopic = useCallback((topic: EmailTopic | null) => {
    setActiveTopicState(topic);
    setOffset(0);
  }, []);

  const setSearchQuery = useCallback((query: string) => {
    setSearchQueryState(query);
    setOffset(0);
  }, []);

  const resetFilters = useCallback(() => {
    setActiveTabState("all");
    setActiveTopicState(null);
    setSearchQueryState("");
    setOffset(0);
  }, []);

  const loadInbox = useCallback(
    async (
      targetOffset: number,
      targetTab: EmailTrayTab,
      targetTopic: EmailTopic | null,
      targetQuery: string,
      signal?: AbortSignal,
    ) => {
      if (!canLoadInbox) {
        setEmails([]);
        setTotal(0);
        setLatestRun(null);
        setStats(null);
        setSelectedEmailId(null);
        setSelectedDetail(null);
        setListError(null);
        return;
      }
      setIsLoadingList(true);
      try {
        const [listPayload, syncPayload, statsPayload] = await Promise.all([
          fetchEmails(
            buildFetchQueryParams(targetTab, targetTopic, targetQuery, targetOffset),
            signal,
          ),
          fetchLatestEmailSync(signal),
          fetchEmailStats(signal),
        ]);
        if (signal?.aborted || !mountedRef.current) return;
        setEmails(listPayload.emails);
        setTotal(listPayload.total);
        setLatestRun(syncPayload.run);
        setStats(statsPayload);
        lastClassifiedRef.current = statsPayload.classified;
        if (!syncPayload.run || syncPayload.run.status !== "running") {
          setSyncNotice(null);
        }
        setListError(null);
      } catch (error) {
        if (signal?.aborted || !mountedRef.current) return;
        setListError(toErrorMessage(error, "Unable to load synced emails."));
      } finally {
        if (!signal?.aborted && mountedRef.current) {
          setIsLoadingList(false);
        }
      }
    },
    [canLoadInbox],
  );

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void loadInbox(offset, activeTab, activeTopic, searchQuery, controller.signal);
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [loadInbox, offset, activeTab, activeTopic, searchQuery]);

  useEffect(() => {
    return () => {
      detailAbortRef.current?.abort();
    };
  }, []);

  const refreshActiveListAndStats = useCallback(async () => {
    const [listPayload, statsPayload] = await Promise.all([
      fetchEmails(
        buildFetchQueryParams(
          activeTabRef.current,
          activeTopicRef.current,
          searchQueryRef.current,
          offsetRef.current,
        ),
      ),
      fetchEmailStats(),
    ]);
    if (!mountedRef.current) return;
    setEmails(listPayload.emails);
    setTotal(listPayload.total);
    setStats(statsPayload);
    lastClassifiedRef.current = statsPayload.classified;
  }, []);

  const loadDetail = useCallback(async (emailId: string) => {
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    setIsLoadingDetail(true);
    setDetailError(null);
    try {
      const detail = await fetchEmailDetail(emailId, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setSelectedDetail(detail);
    } catch (error) {
      if (controller.signal.aborted || !mountedRef.current) return;
      setDetailError(toErrorMessage(error, "Unable to load email body."));
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setIsLoadingDetail(false);
      }
    }
  }, []);

  const persistReadState = useCallback(async (emailId: string) => {
    setEmails((prev) =>
      prev.map((item) => (item.id === emailId ? { ...item, is_read: true } : item)),
    );
    try {
      const updated = await markEmailRead(emailId, true);
      if (!mountedRef.current) return;
      setEmails((prev) => prev.map((item) => (item.id === emailId ? updated : item)));
      setSelectedDetail((prev) =>
        prev && prev.id === emailId ? { ...prev, is_read: updated.is_read } : prev,
      );
    } catch {
      // Non-fatal: keep reader pane usable even if read-state persistence fails transiently.
    }
  }, []);

  const selectEmail = useCallback(
    (emailId: string | null) => {
      setSelectedEmailId(emailId);
      setSelectedDetail(null);
      setDetailError(null);
      if (emailId) {
        const target = emailsRef.current.find((item) => item.id === emailId);
        if (target && !target.is_read) {
          void persistReadState(emailId);
        }
        void loadDetail(emailId);
      } else {
        detailAbortRef.current?.abort();
        setIsLoadingDetail(false);
      }
    },
    [loadDetail, persistReadState],
  );

  const activeRunningId = latestRun?.status === "running" ? latestRun.id : null;
  useEffect(() => {
    if (!activeRunningId || !canLoadInbox) {
      return;
    }
    let cancelled = false;
    let timerId: number | undefined;

    const pollOnce = async () => {
      try {
        const syncPayload = await fetchLatestEmailSync();
        if (cancelled || !mountedRef.current) return;
        setLatestRun(syncPayload.run);
        if (!syncPayload.run || syncPayload.run.status !== "running") {
          await refreshActiveListAndStats();
          if (cancelled || !mountedRef.current) return;
          setSyncNotice(null);
          await onConnectionRefresh();
          return;
        }
      } catch {
        // Retry on next tick for transient polling errors.
      }
      if (!cancelled && mountedRef.current) {
        timerId = window.setTimeout(() => {
          void pollOnce();
        }, SYNC_POLL_INTERVAL_MS);
      }
    };

    timerId = window.setTimeout(() => {
      void pollOnce();
    }, SYNC_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
  }, [activeRunningId, canLoadInbox, onConnectionRefresh, refreshActiveListAndStats]);

  const activeTriage = Boolean(stats?.triage.active);
  useEffect(() => {
    if (!activeTriage || !canLoadInbox) {
      return;
    }
    let cancelled = false;
    let timerId: number | undefined;

    const pollTriage = async () => {
      try {
        const nextStats = await fetchEmailStats();
        if (cancelled || !mountedRef.current) return;
        setStats(nextStats);
        if (
          nextStats.classified > lastClassifiedRef.current ||
          !nextStats.triage.active
        ) {
          lastClassifiedRef.current = nextStats.classified;
          const listPayload = await fetchEmails(
            buildFetchQueryParams(
              activeTabRef.current,
              activeTopicRef.current,
              searchQueryRef.current,
              offsetRef.current,
            ),
          );
          if (cancelled || !mountedRef.current) return;
          setEmails(listPayload.emails);
          setTotal(listPayload.total);
        }
        if (!nextStats.triage.active) {
          return;
        }
      } catch {
        // Retry on next tick for transient polling errors.
      }
      if (!cancelled && mountedRef.current) {
        timerId = window.setTimeout(() => {
          void pollTriage();
        }, TRIAGE_POLL_INTERVAL_MS);
      }
    };

    timerId = window.setTimeout(() => {
      void pollTriage();
    }, TRIAGE_POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
  }, [activeTriage, canLoadInbox]);

  const triggerSync = useCallback(
    async (mode: EmailSyncMode) => {
      if (isSyncSubmitting || latestRun?.status === "running") {
        return;
      }
      setIsSyncSubmitting(true);
      setListError(null);
      setSyncNotice(null);
      try {
        const result = await triggerEmailSync(mode, false);
        if (!mountedRef.current) return;
        setLatestRun(result.run);

        if (result.already_running && result.run.status === "running") {
          setSyncNotice("Gmail sync is already in progress. Showing active sync status.");
          return;
        }
        if (result.run.status === "running") {
          return;
        }

        const nextOffset = mode === "initial" || mode === "new" ? 0 : offsetRef.current;
        if (mode === "initial" || mode === "new") {
          setOffset(0);
        }
        const [listPayload, statsPayload] = await Promise.all([
          fetchEmails(
            buildFetchQueryParams(
              activeTabRef.current,
              activeTopicRef.current,
              searchQueryRef.current,
              nextOffset,
            ),
          ),
          fetchEmailStats(),
        ]);
        if (!mountedRef.current) return;
        setEmails(listPayload.emails);
        setTotal(listPayload.total);
        setStats(statsPayload);
        lastClassifiedRef.current = statsPayload.classified;
        await onConnectionRefresh();
      } catch (error) {
        if (!mountedRef.current) return;
        setListError(toErrorMessage(error, "Gmail sync failed."));
        if (error instanceof ApiProblemError && error.problem.code === "GMAIL_REAUTH_REQUIRED") {
          await onConnectionRefresh();
        }
      } finally {
        if (mountedRef.current) {
          setIsSyncSubmitting(false);
        }
      }
    },
    [isSyncSubmitting, latestRun?.status, onConnectionRefresh],
  );

  const startTriage = useCallback(async () => {
    if (isStartingTriage) {
      return;
    }
    setIsStartingTriage(true);
    setListError(null);
    try {
      const triageState = await startEmailTriage();
      if (!mountedRef.current) return;
      const [statsPayload, listPayload] = await Promise.all([
        fetchEmailStats(),
        fetchEmails(
          buildFetchQueryParams(
            activeTabRef.current,
            activeTopicRef.current,
            searchQueryRef.current,
            offsetRef.current,
          ),
        ),
      ]);
      if (!mountedRef.current) return;
      setStats({ ...statsPayload, triage: triageState.active ? triageState : statsPayload.triage });
      setEmails(listPayload.emails);
      setTotal(listPayload.total);
      lastClassifiedRef.current = statsPayload.classified;
    } catch (error) {
      if (!mountedRef.current) return;
      setListError(toErrorMessage(error, "Unable to start email triage."));
    } finally {
      if (mountedRef.current) {
        setIsStartingTriage(false);
      }
    }
  }, [isStartingTriage]);

  const correctTray = useCallback(
    async (emailId: string, tray: EmailTray) => {
      setIsMutating(true);
      setListError(null);
      try {
        const updated = await submitEmailFeedback(emailId, "corrected_tray", tray);
        if (!mountedRef.current) return;
        setSelectedDetail((prev) =>
          prev && prev.id === emailId
            ? {
                ...prev,
                tray: updated.tray,
                effective_tray: updated.effective_tray,
                predicted_tray: updated.predicted_tray,
                corrected_tray: updated.corrected_tray,
              }
            : prev,
        );
        await refreshActiveListAndStats();
      } catch (error) {
        if (!mountedRef.current) return;
        setListError(toErrorMessage(error, "Unable to move email to tray."));
      } finally {
        if (mountedRef.current) {
          setIsMutating(false);
        }
      }
    },
    [refreshActiveListAndStats],
  );

  const toggleHandled = useCallback(
    async (emailId: string, handled: boolean) => {
      setIsMutating(true);
      setListError(null);
      try {
        const updated = await submitEmailFeedback(
          emailId,
          handled ? "handled" : "unhandled",
          null,
        );
        if (!mountedRef.current) return;
        if (handled && activeTabRef.current !== "done") {
          setUndoToast({ message: "Marked 1 email as done.", emailIds: [emailId] });
          if (selectedEmailId === emailId) {
            setSelectedEmailId(null);
            setSelectedDetail(null);
          }
        } else if (!handled && activeTabRef.current === "done") {
          if (selectedEmailId === emailId) {
            setSelectedEmailId(null);
            setSelectedDetail(null);
          }
        } else {
          setSelectedDetail((prev) =>
            prev && prev.id === emailId ? { ...prev, is_handled: updated.is_handled } : prev,
          );
        }
        await refreshActiveListAndStats();
      } catch (error) {
        if (!mountedRef.current) return;
        setListError(toErrorMessage(error, "Unable to update handled state."));
      } finally {
        if (mountedRef.current) {
          setIsMutating(false);
        }
      }
    },
    [refreshActiveListAndStats, selectedEmailId],
  );

  const markAllTrayDone = useCallback(
    async (tray: EmailTray) => {
      setIsMutating(true);
      setListError(null);
      try {
        const res = await markTrayAllHandled(tray);
        if (!mountedRef.current) return;
        if (res.count > 0) {
          setUndoToast({
            message: `Marked ${res.count} ${res.count === 1 ? "email" : "emails"} in ${EMAIL_TRAY_LABELS[tray]} as done.`,
            emailIds: res.email_ids,
          });
          if (selectedEmailId && res.email_ids.includes(selectedEmailId)) {
            setSelectedEmailId(null);
            setSelectedDetail(null);
          }
        }
        await refreshActiveListAndStats();
      } catch (error) {
        if (!mountedRef.current) return;
        setListError(toErrorMessage(error, "Unable to mark tray emails as done."));
      } finally {
        if (mountedRef.current) {
          setIsMutating(false);
        }
      }
    },
    [refreshActiveListAndStats, selectedEmailId],
  );

  const undoLastHandled = useCallback(async () => {
    if (!undoToast || undoToast.emailIds.length === 0) {
      setUndoToast(null);
      return;
    }
    const ids = [...undoToast.emailIds];
    setIsMutating(true);
    setListError(null);
    try {
      await Promise.all(ids.map((id) => submitEmailFeedback(id, "unhandled", null)));
      if (!mountedRef.current) return;
      setUndoToast(null);
      await refreshActiveListAndStats();
    } catch (error) {
      if (!mountedRef.current) return;
      setListError(toErrorMessage(error, "Unable to undo handled emails."));
    } finally {
      if (mountedRef.current) {
        setIsMutating(false);
      }
    }
  }, [refreshActiveListAndStats, undoToast]);

  const dismissUndoToast = useCallback(() => {
    setUndoToast(null);
  }, []);

  const reloadEmails = useCallback(async () => {
    await loadInbox(offset, activeTab, activeTopic, searchQuery);
  }, [activeTab, activeTopic, loadInbox, offset, searchQuery]);

  const selectedEmail = emails.find((item) => item.id === selectedEmailId) ?? null;

  return {
    emails,
    total,
    limit: DEFAULT_PAGE_LIMIT,
    offset,
    setOffset,
    activeTab,
    setActiveTab,
    activeTopic,
    setActiveTopic,
    searchQuery,
    setSearchQuery,
    resetFilters,
    latestRun,
    stats,
    isSyncing,
    isTriaging,
    isStartingTriage,
    isLoadingList,
    isMutating,
    syncNotice,
    undoToast,
    dismissUndoToast,
    listError,
    selectedEmailId,
    selectedEmail,
    selectedDetail,
    isLoadingDetail,
    detailError,
    selectEmail,
    retryDetail: () => {
      if (selectedEmailId) void loadDetail(selectedEmailId);
    },
    triggerSync,
    startTriage,
    correctTray,
    toggleHandled,
    markAllTrayDone,
    undoLastHandled,
    reloadEmails,
  };
}
