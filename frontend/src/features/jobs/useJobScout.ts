import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  fetchJobPostings,
  fetchJobsBoards,
  fetchJobWatches,
  fetchLatestJobsSync,
  submitJobsOnboarding,
  triggerJobsSync,
  updateJobPostingStatus,
} from "./api";
import type {
  JobPosting,
  JobPostingStatus,
  JobsBoardsMetadata,
  JobsOnboardingPayload,
  JobSyncRun,
  JobWatch,
} from "./types";

const SYNC_POLL_INTERVAL_MS = 1000;

export function useJobScout() {
  const [boardsMeta, setBoardsMeta] = useState<JobsBoardsMetadata | null>(null);
  const [watches, setWatches] = useState<JobWatch[]>([]);
  const [postings, setPostings] = useState<JobPosting[]>([]);
  const [total, setTotal] = useState(0);
  const [latestRun, setLatestRun] = useState<JobSyncRun | null>(null);
  const [statusFilter, setStatusFilter] = useState<JobPostingStatus | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [isSyncSubmitting, setIsSyncSubmitting] = useState(false);
  const [isOnboardingSubmitting, setIsOnboardingSubmitting] = useState(false);
  const [mutatingPostingId, setMutatingPostingId] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const hasLoadedOnceRef = useRef(false);
  const statusFilterRef = useRef(statusFilter);
  const searchQueryRef = useRef(searchQuery);

  statusFilterRef.current = statusFilter;
  searchQueryRef.current = searchQuery;

  const isSyncing = isSyncSubmitting || latestRun?.status === "running";

  const loadAll = useCallback(
    async (
      activeStatus: JobPostingStatus | null,
      activeQuery: string,
      signal?: AbortSignal,
    ): Promise<void> => {
      if (!hasLoadedOnceRef.current) {
        setIsLoading(true);
      }
      try {
        const [metaPayload, watchesPayload, syncPayload, postingsPayload] = await Promise.all([
          fetchJobsBoards(signal),
          fetchJobWatches(signal),
          fetchLatestJobsSync(signal),
          fetchJobPostings(
            { status: activeStatus, query: activeQuery, limit: 50, offset: 0 },
            signal,
          ),
        ]);
        if (signal?.aborted || !mountedRef.current) {
          return;
        }
        hasLoadedOnceRef.current = true;
        setBoardsMeta(metaPayload);
        setWatches(watchesPayload.watches);
        setLatestRun(syncPayload.run);
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        if (!syncPayload.run || syncPayload.run.status !== "running") {
          setSyncNotice(null);
        }
        setErrorMessage(null);
      } catch (error: unknown) {
        if (signal?.aborted || !mountedRef.current) {
          return;
        }
        setErrorMessage(
          error instanceof ApiProblemError
            ? error.problem.detail
            : error instanceof Error
              ? error.message
              : "Unable to load Jobs workspace.",
        );
      } finally {
        if (!signal?.aborted && mountedRef.current) {
          setIsLoading(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void loadAll(statusFilter, searchQuery, controller.signal);

    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [loadAll, statusFilter, searchQuery]);

  const activeRunningId = latestRun?.status === "running" ? latestRun.id : null;

  useEffect(() => {
    if (!activeRunningId) {
      return;
    }
    let cancelled = false;
    let timerId: number | undefined;

    const pollOnce = async () => {
      try {
        const syncPayload = await fetchLatestJobsSync();
        if (cancelled || !mountedRef.current) {
          return;
        }
        setLatestRun(syncPayload.run);
        const [postingsPayload, watchesPayload] = await Promise.all([
          fetchJobPostings({
            status: statusFilterRef.current,
            query: searchQueryRef.current,
            limit: 50,
            offset: 0,
          }),
          fetchJobWatches(),
        ]);
        if (cancelled || !mountedRef.current) {
          return;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        setWatches(watchesPayload.watches);
        if (!syncPayload.run || syncPayload.run.status !== "running") {
          setSyncNotice(null);
          return;
        }
      } catch {
        // Ignore transient poll errors while scan is active.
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
  }, [activeRunningId]);

  const reload = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    await loadAll(statusFilter, searchQuery);
  }, [loadAll, searchQuery, statusFilter]);

  const completeOnboarding = useCallback(
    async (payload: JobsOnboardingPayload): Promise<boolean> => {
      setIsOnboardingSubmitting(true);
      setErrorMessage(null);
      try {
        const response = await submitJobsOnboarding({
          ...payload,
          background: payload.background ?? false,
        });
        if (!mountedRef.current) {
          return false;
        }
        setWatches(response.watches);
        setLatestRun(response.sync.run);
        const postingsPayload = await fetchJobPostings({
          status: statusFilterRef.current,
          query: searchQueryRef.current,
          limit: 50,
          offset: 0,
        });
        if (!mountedRef.current) {
          return false;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        return true;
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return false;
        }
        setErrorMessage(
          error instanceof ApiProblemError
            ? error.problem.detail
            : error instanceof Error
              ? error.message
              : "Unable to complete Job Scout setup.",
        );
        return false;
      } finally {
        if (mountedRef.current) {
          setIsOnboardingSubmitting(false);
        }
      }
    },
    [],
  );

  const scanNow = useCallback(async (): Promise<void> => {
    if (isSyncSubmitting || latestRun?.status === "running") {
      return;
    }
    setIsSyncSubmitting(true);
    setErrorMessage(null);
    setSyncNotice(null);
    try {
      const result = await triggerJobsSync(true);
      if (!mountedRef.current) {
        return;
      }
      setLatestRun(result.run);
      if (result.already_running && result.run.status === "running") {
        setSyncNotice("Scan is already running. Showing live board progress.");
        return;
      }
      if (result.run.status !== "running") {
        const postingsPayload = await fetchJobPostings({
          status: statusFilterRef.current,
          query: searchQueryRef.current,
          limit: 50,
          offset: 0,
        });
        if (!mountedRef.current) {
          return;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
      }
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return;
      }
      setErrorMessage(
        error instanceof ApiProblemError
          ? error.problem.detail
          : error instanceof Error
            ? error.message
            : "Job scan failed.",
      );
    } finally {
      if (mountedRef.current) {
        setIsSyncSubmitting(false);
      }
    }
  }, [isSyncSubmitting, latestRun?.status]);

  const setPostingStatus = useCallback(
    async (postingId: string, nextStatus: JobPostingStatus): Promise<void> => {
      setMutatingPostingId(postingId);
      setErrorMessage(null);
      try {
        const updated = await updateJobPostingStatus(postingId, nextStatus);
        if (!mountedRef.current) {
          return;
        }
        setPostings((prev) => {
          const mapped = prev.map((item) => (item.id === postingId ? updated : item));
          if (statusFilterRef.current !== null && updated.status !== statusFilterRef.current) {
            return mapped.filter((item) => item.id !== postingId);
          }
          return mapped;
        });
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return;
        }
        setErrorMessage(
          error instanceof ApiProblemError
            ? error.problem.detail
            : error instanceof Error
              ? error.message
              : "Failed to update posting status.",
        );
      } finally {
        if (mountedRef.current) {
          setMutatingPostingId(null);
        }
      }
    },
    [],
  );

  return {
    boardsMeta,
    watches,
    postings,
    total,
    latestRun,
    statusFilter,
    setStatusFilter,
    searchQuery,
    setSearchQuery,
    isLoading,
    isSyncing,
    isOnboardingSubmitting,
    mutatingPostingId,
    syncNotice,
    errorMessage,
    reload,
    completeOnboarding,
    scanNow,
    setPostingStatus,
  };
}
