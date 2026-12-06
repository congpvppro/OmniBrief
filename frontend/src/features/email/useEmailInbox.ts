import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  fetchEmailDetail,
  fetchEmails,
  fetchLatestEmailSync,
  triggerEmailSync,
} from "./api";
import type {
  EmailConnectionStatus,
  EmailDetail,
  EmailItem,
  EmailSyncMode,
  EmailSyncRun,
} from "./types";

const DEFAULT_PAGE_LIMIT = 50;
const SYNC_POLL_INTERVAL_MS = 1000;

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

export function useEmailInbox({
  connectionStatus,
  onConnectionRefresh,
}: UseEmailInboxOptions) {
  const [emails, setEmails] = useState<EmailItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [latestRun, setLatestRun] = useState<EmailSyncRun | null>(null);
  const [selectedEmailId, setSelectedEmailId] = useState<string | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<EmailDetail | null>(null);
  const [isLoadingList, setIsLoadingList] = useState(false);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [isSyncSubmitting, setIsSyncSubmitting] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const detailAbortRef = useRef<AbortController | null>(null);
  const offsetRef = useRef(offset);
  offsetRef.current = offset;

  const canLoadInbox = connectionStatus === "connected" || connectionStatus === "needs_reauth";
  const isSyncing = isSyncSubmitting || latestRun?.status === "running";

  const loadInbox = useCallback(
    async (targetOffset: number, signal?: AbortSignal) => {
      if (!canLoadInbox) {
        setEmails([]);
        setTotal(0);
        setLatestRun(null);
        setSelectedEmailId(null);
        setSelectedDetail(null);
        setListError(null);
        return;
      }
      setIsLoadingList(true);
      try {
        const [listPayload, syncPayload] = await Promise.all([
          fetchEmails({ limit: DEFAULT_PAGE_LIMIT, offset: targetOffset }, signal),
          fetchLatestEmailSync(signal),
        ]);
        if (signal?.aborted || !mountedRef.current) return;
        setEmails(listPayload.emails);
        setTotal(listPayload.total);
        setLatestRun(syncPayload.run);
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
    void loadInbox(offset, controller.signal);
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [loadInbox, offset]);

  useEffect(() => {
    return () => {
      detailAbortRef.current?.abort();
    };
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

  const selectEmail = useCallback(
    (emailId: string | null) => {
      setSelectedEmailId(emailId);
      setSelectedDetail(null);
      setDetailError(null);
      if (emailId) {
        void loadDetail(emailId);
      } else {
        detailAbortRef.current?.abort();
        setIsLoadingDetail(false);
      }
    },
    [loadDetail],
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
          const listPayload = await fetchEmails({
            limit: DEFAULT_PAGE_LIMIT,
            offset: offsetRef.current,
          });
          if (cancelled || !mountedRef.current) return;
          setSyncNotice(null);
          setEmails(listPayload.emails);
          setTotal(listPayload.total);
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
  }, [activeRunningId, canLoadInbox, onConnectionRefresh]);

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

        const listPayload = await fetchEmails({
          limit: DEFAULT_PAGE_LIMIT,
          offset: mode === "initial" || mode === "new" ? 0 : offsetRef.current,
        });
        if (!mountedRef.current) return;
        if (mode === "initial" || mode === "new") {
          setOffset(0);
        }
        setEmails(listPayload.emails);
        setTotal(listPayload.total);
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

  const reloadEmails = useCallback(async () => {
    await loadInbox(offset);
  }, [loadInbox, offset]);

  const selectedEmail = emails.find((item) => item.id === selectedEmailId) ?? null;

  return {
    emails,
    total,
    limit: DEFAULT_PAGE_LIMIT,
    offset,
    setOffset,
    latestRun,
    isSyncing,
    isLoadingList,
    syncNotice,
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
    reloadEmails,
  };
}
