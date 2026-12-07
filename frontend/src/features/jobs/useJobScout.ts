import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  createJobWatch,
  deleteJobPosting,
  deleteJobWatch,
  fetchJobPostingDetail,
  fetchJobPostingFacets,
  fetchJobPostings,
  fetchJobsBoards,
  fetchJobWatches,
  fetchLatestJobsSync,
  submitJobsOnboarding,
  triggerJobsSync,
  updateJobPostingStatus,
  updateJobWatch,
} from "./api";
import type {
  CreateJobWatchPayload,
  JobPosting,
  JobPostingFacets,
  JobPostingFilters,
  JobPostingSort,
  JobPostingStatus,
  JobsBoardsMetadata,
  JobsOnboardingPayload,
  JobSyncRun,
  JobWatch,
  RoleCategory,
  SeniorityLevel,
  UpdateJobWatchPayload,
  WorkMode,
} from "./types";

const SYNC_POLL_INTERVAL_MS = 1000;

const DEFAULT_FILTERS: JobPostingFilters = {
  status: null,
  includeExpired: false,
  roleCategory: null,
  workMode: null,
  seniority: null,
  board: null,
  label: null,
  skill: null,
  salaryDisclosed: false,
  query: "",
  sort: "newest",
  limit: 24,
  offset: 0,
};

const EMPTY_FACETS: JobPostingFacets = {
  role_categories: [],
  work_modes: [],
  seniorities: [],
  boards: [],
  top_labels: [],
  top_skills: [],
};

function toErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiProblemError) {
    return error.problem.detail;
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message;
  }
  return fallback;
}

export function useJobScout() {
  const [boardsMeta, setBoardsMeta] = useState<JobsBoardsMetadata | null>(null);
  const [watches, setWatches] = useState<JobWatch[]>([]);
  const [postings, setPostings] = useState<JobPosting[]>([]);
  const [facets, setFacets] = useState<JobPostingFacets>(EMPTY_FACETS);
  const [total, setTotal] = useState(0);
  const [latestRun, setLatestRun] = useState<JobSyncRun | null>(null);
  const [filters, setFilters] = useState<JobPostingFilters>(DEFAULT_FILTERS);
  const [isLoading, setIsLoading] = useState(true);
  const [isSyncSubmitting, setIsSyncSubmitting] = useState(false);
  const [isOnboardingSubmitting, setIsOnboardingSubmitting] = useState(false);
  const [mutatingPostingId, setMutatingPostingId] = useState<string | null>(null);
  const [isWatchSubmitting, setIsWatchSubmitting] = useState(false);
  const [pendingWatchId, setPendingWatchId] = useState<string | null>(null);
  const [watchActionError, setWatchActionError] = useState<string | null>(null);
  const [selectedPostingId, setSelectedPostingId] = useState<string | null>(null);
  const [selectedPostingDetail, setSelectedPostingDetail] = useState<JobPosting | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const hasLoadedOnceRef = useRef(false);
  const filtersRef = useRef(filters);
  const detailAbortRef = useRef<AbortController | null>(null);

  filtersRef.current = filters;

  const isSyncing = isSyncSubmitting || latestRun?.status === "running";

  const loadFacetsSafely = useCallback(
    async (
      status: JobPostingStatus | null,
      includeExpired: boolean,
      signal?: AbortSignal,
    ): Promise<JobPostingFacets> => {
      try {
        return await fetchJobPostingFacets({ status, includeExpired }, signal);
      } catch (error: unknown) {
        if (signal?.aborted) {
          throw error;
        }
        return EMPTY_FACETS;
      }
    },
    [],
  );

  const loadAll = useCallback(
    async (activeFilters: JobPostingFilters, signal?: AbortSignal): Promise<void> => {
      if (!hasLoadedOnceRef.current) {
        setIsLoading(true);
      }
      try {
        const [metaPayload, watchesPayload, syncPayload, postingsPayload, facetsPayload] =
          await Promise.all([
            fetchJobsBoards(signal),
            fetchJobWatches(signal),
            fetchLatestJobsSync(signal),
            fetchJobPostings(activeFilters, signal),
            loadFacetsSafely(activeFilters.status, activeFilters.includeExpired, signal),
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
        setFacets(facetsPayload);
        if (!syncPayload.run || syncPayload.run.status !== "running") {
          setSyncNotice(null);
        }
        setErrorMessage(null);
      } catch (error: unknown) {
        if (signal?.aborted || !mountedRef.current) {
          return;
        }
        setErrorMessage(toErrorMessage(error, "Unable to load Jobs workspace."));
      } finally {
        if (!signal?.aborted && mountedRef.current) {
          setIsLoading(false);
        }
      }
    },
    [loadFacetsSafely],
  );

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void loadAll(filters, controller.signal);

    return () => {
      mountedRef.current = false;
      controller.abort();
      detailAbortRef.current?.abort();
    };
  }, [filters, loadAll]);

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
        const currentFilters = filtersRef.current;
        const [postingsPayload, watchesPayload, facetsPayload] = await Promise.all([
          fetchJobPostings(currentFilters),
          fetchJobWatches(),
          loadFacetsSafely(currentFilters.status, currentFilters.includeExpired),
        ]);
        if (cancelled || !mountedRef.current) {
          return;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        setWatches(watchesPayload.watches);
        setFacets(facetsPayload);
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
  }, [activeRunningId, loadFacetsSafely]);

  const reload = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    await loadAll(filtersRef.current);
  }, [loadAll]);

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
        const currentFilters = filtersRef.current;
        const [postingsPayload, facetsPayload] = await Promise.all([
          fetchJobPostings(currentFilters),
          loadFacetsSafely(currentFilters.status, currentFilters.includeExpired),
        ]);
        if (!mountedRef.current) {
          return false;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        setFacets(facetsPayload);
        return true;
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return false;
        }
        setErrorMessage(toErrorMessage(error, "Unable to complete Job Scout setup."));
        return false;
      } finally {
        if (mountedRef.current) {
          setIsOnboardingSubmitting(false);
        }
      }
    },
    [loadFacetsSafely],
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
        const currentFilters = filtersRef.current;
        const [postingsPayload, facetsPayload] = await Promise.all([
          fetchJobPostings(currentFilters),
          loadFacetsSafely(currentFilters.status, currentFilters.includeExpired),
        ]);
        if (!mountedRef.current) {
          return;
        }
        setPostings(postingsPayload.postings);
        setTotal(postingsPayload.total);
        setFacets(facetsPayload);
      }
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return;
      }
      setErrorMessage(toErrorMessage(error, "Job scan failed."));
    } finally {
      if (mountedRef.current) {
        setIsSyncSubmitting(false);
      }
    }
  }, [isSyncSubmitting, latestRun?.status, loadFacetsSafely]);

  const setPostingStatus = useCallback(
    async (postingId: string, nextStatus: JobPostingStatus): Promise<void> => {
      setMutatingPostingId(postingId);
      setErrorMessage(null);
      try {
        const updated = await updateJobPostingStatus(postingId, nextStatus);
        if (!mountedRef.current) {
          return;
        }
        const activeStatus = filtersRef.current.status;
        const removedFromList = activeStatus !== null && updated.status !== activeStatus;
        setPostings((prev) => {
          const mapped = prev.map((item) => (item.id === postingId ? updated : item));
          if (removedFromList) {
            return mapped.filter((item) => item.id !== postingId);
          }
          return mapped;
        });
        if (removedFromList) {
          setTotal((prev) => Math.max(0, prev - 1));
        }
        setSelectedPostingDetail((prev) => (prev && prev.id === postingId ? updated : prev));
        const currentFilters = filtersRef.current;
        void loadFacetsSafely(currentFilters.status, currentFilters.includeExpired).then(
          (nextFacets) => {
            if (mountedRef.current) {
              setFacets(nextFacets);
            }
          },
          () => undefined,
        );
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return;
        }
        setErrorMessage(toErrorMessage(error, "Failed to update posting status."));
      } finally {
        if (mountedRef.current) {
          setMutatingPostingId(null);
        }
      }
    },
    [loadFacetsSafely],
  );

  const loadPostingDetail = useCallback(async (postingId: string): Promise<void> => {
    detailAbortRef.current?.abort();
    const controller = new AbortController();
    detailAbortRef.current = controller;
    setIsLoadingDetail(true);
    setDetailError(null);
    try {
      const detail = await fetchJobPostingDetail(postingId, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) {
        return;
      }
      setSelectedPostingDetail(detail);
    } catch (error: unknown) {
      if (controller.signal.aborted || !mountedRef.current) {
        return;
      }
      setDetailError(toErrorMessage(error, "Unable to load full job description."));
    } finally {
      if (!controller.signal.aborted && mountedRef.current) {
        setIsLoadingDetail(false);
      }
    }
  }, []);

  const openPostingDrawer = useCallback(
    (postingId: string): void => {
      setSelectedPostingId(postingId);
      setSelectedPostingDetail((prev) => (prev?.id === postingId ? prev : null));
      void loadPostingDetail(postingId);
    },
    [loadPostingDetail],
  );

  const closePostingDrawer = useCallback((): void => {
    detailAbortRef.current?.abort();
    detailAbortRef.current = null;
    setSelectedPostingId(null);
    setSelectedPostingDetail(null);
    setIsLoadingDetail(false);
    setDetailError(null);
  }, []);

  const deletePosting = useCallback(
    async (postingId: string): Promise<boolean> => {
      setMutatingPostingId(postingId);
      setErrorMessage(null);
      try {
        await deleteJobPosting(postingId);
        if (!mountedRef.current) {
          return false;
        }
        setPostings((prev) => prev.filter((item) => item.id !== postingId));
        setTotal((prev) => Math.max(0, prev - 1));
        if (selectedPostingId === postingId || selectedPostingDetail?.id === postingId) {
          closePostingDrawer();
        }
        const currentFilters = filtersRef.current;
        void loadFacetsSafely(currentFilters.status, currentFilters.includeExpired).then(
          (nextFacets) => {
            if (mountedRef.current) {
              setFacets(nextFacets);
            }
          },
          () => undefined,
        );
        return true;
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return false;
        }
        setErrorMessage(toErrorMessage(error, "Failed to delete job posting."));
        return false;
      } finally {
        if (mountedRef.current) {
          setMutatingPostingId(null);
        }
      }
    },
    [closePostingDrawer, loadFacetsSafely, selectedPostingDetail?.id, selectedPostingId],
  );

  const retryPostingDetail = useCallback((): void => {
    if (selectedPostingId) {
      void loadPostingDetail(selectedPostingId);
    }
  }, [loadPostingDetail, selectedPostingId]);

  const createWatch = useCallback(async (payload: CreateJobWatchPayload): Promise<boolean> => {
    setIsWatchSubmitting(true);
    setWatchActionError(null);
    try {
      const created = await createJobWatch(payload);
      if (!mountedRef.current) {
        return false;
      }
      setWatches((prev) => [created, ...prev]);
      return true;
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return false;
      }
      setWatchActionError(toErrorMessage(error, "Unable to create Job Watch."));
      return false;
    } finally {
      if (mountedRef.current) {
        setIsWatchSubmitting(false);
      }
    }
  }, []);

  const updateWatch = useCallback(
    async (watchId: string, payload: UpdateJobWatchPayload): Promise<boolean> => {
      setPendingWatchId(watchId);
      setIsWatchSubmitting(true);
      setWatchActionError(null);
      try {
        const updated = await updateJobWatch(watchId, payload);
        if (!mountedRef.current) {
          return false;
        }
        setWatches((prev) => prev.map((item) => (item.id === watchId ? updated : item)));
        return true;
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return false;
        }
        setWatchActionError(toErrorMessage(error, "Unable to update Job Watch."));
        return false;
      } finally {
        if (mountedRef.current) {
          setPendingWatchId(null);
          setIsWatchSubmitting(false);
        }
      }
    },
    [],
  );

  const toggleWatchEnabled = useCallback(
    async (watch: JobWatch): Promise<boolean> => {
      return updateWatch(watch.id, { is_enabled: !watch.is_enabled });
    },
    [updateWatch],
  );

  const deleteWatch = useCallback(async (watchId: string): Promise<boolean> => {
    setPendingWatchId(watchId);
    setWatchActionError(null);
    try {
      await deleteJobWatch(watchId);
      if (!mountedRef.current) {
        return false;
      }
      setWatches((prev) => prev.filter((item) => item.id !== watchId));
      return true;
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return false;
      }
      setWatchActionError(toErrorMessage(error, "Unable to delete Job Watch."));
      return false;
    } finally {
      if (mountedRef.current) {
        setPendingWatchId(null);
      }
    }
  }, []);

  const clearWatchError = useCallback((): void => {
    setWatchActionError(null);
  }, []);

  const setStatusFilter = useCallback((status: JobPostingStatus | null) => {
    setFilters((prev) => ({ ...prev, status, offset: 0 }));
  }, []);

  const setIncludeExpired = useCallback((includeExpired: boolean) => {
    setFilters((prev) => ({ ...prev, includeExpired, offset: 0 }));
  }, []);

  const setRoleCategory = useCallback((roleCategory: RoleCategory | null) => {
    setFilters((prev) => ({ ...prev, roleCategory, offset: 0 }));
  }, []);

  const setWorkMode = useCallback((workMode: WorkMode | null) => {
    setFilters((prev) => ({ ...prev, workMode, offset: 0 }));
  }, []);

  const setSeniority = useCallback((seniority: SeniorityLevel | null) => {
    setFilters((prev) => ({ ...prev, seniority, offset: 0 }));
  }, []);

  const setBoard = useCallback((board: string | null) => {
    setFilters((prev) => ({ ...prev, board, offset: 0 }));
  }, []);

  const setLabel = useCallback((label: string | null) => {
    setFilters((prev) => ({ ...prev, label, offset: 0 }));
  }, []);

  const setSkill = useCallback((skill: string | null) => {
    setFilters((prev) => ({ ...prev, skill, offset: 0 }));
  }, []);

  const setSalaryDisclosed = useCallback((salaryDisclosed: boolean) => {
    setFilters((prev) => ({ ...prev, salaryDisclosed, offset: 0 }));
  }, []);

  const setSearchQuery = useCallback((query: string) => {
    setFilters((prev) => ({ ...prev, query, offset: 0 }));
  }, []);

  const setSort = useCallback((sort: JobPostingSort) => {
    setFilters((prev) => ({ ...prev, sort, offset: 0 }));
  }, []);

  const setOffset = useCallback((offset: number) => {
    setFilters((prev) => ({ ...prev, offset: Math.max(0, offset) }));
  }, []);

  const resetFilters = useCallback(() => {
    setFilters(DEFAULT_FILTERS);
  }, []);

  const hasActiveFilters = useMemo(
    () =>
      Boolean(
        filters.status !== null ||
          filters.includeExpired ||
          filters.roleCategory !== null ||
          filters.workMode !== null ||
          filters.seniority !== null ||
          filters.board !== null ||
          filters.label !== null ||
          filters.skill !== null ||
          filters.salaryDisclosed ||
          filters.query.trim() ||
          filters.sort !== "newest",
      ),
    [filters],
  );

  const selectedPosting = useMemo(() => {
    if (!selectedPostingId) {
      return null;
    }
    if (selectedPostingDetail && selectedPostingDetail.id === selectedPostingId) {
      return selectedPostingDetail;
    }
    return postings.find((item) => item.id === selectedPostingId) ?? null;
  }, [postings, selectedPostingDetail, selectedPostingId]);

  return {
    boardsMeta,
    watches,
    postings,
    facets,
    total,
    latestRun,
    filters,
    hasActiveFilters,
    statusFilter: filters.status,
    setStatusFilter,
    setIncludeExpired,
    setRoleCategory,
    setWorkMode,
    setSeniority,
    setBoard,
    setLabel,
    setSkill,
    setSalaryDisclosed,
    searchQuery: filters.query,
    setSearchQuery,
    setSort,
    setOffset,
    resetFilters,
    selectedPosting,
    selectedPostingId,
    isLoadingDetail,
    detailError,
    openPostingDrawer,
    closePostingDrawer,
    retryPostingDetail,
    isLoading,
    isSyncing,
    isOnboardingSubmitting,
    mutatingPostingId,
    isWatchSubmitting,
    pendingWatchId,
    watchActionError,
    clearWatchError,
    createWatch,
    updateWatch,
    toggleWatchEnabled,
    deleteWatch,
    syncNotice,
    errorMessage,
    reload,
    completeOnboarding,
    scanNow,
    setPostingStatus,
    deletePosting,
  };
}
