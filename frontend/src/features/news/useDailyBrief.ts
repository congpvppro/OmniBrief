import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  fetchBriefDates,
  fetchDailyBrief,
  fetchLatestSyncRun,
  triggerManualSync,
} from "./api";
import type {
  ArticleSummary,
  BriefDateBucket,
  BriefFacets,
  BriefFilters,
  DailyBriefResponse,
  SyncRun,
} from "./types";

const DEFAULT_FILTERS: BriefFilters = {
  date: null,
  category: null,
  sourceType: null,
  sourceId: null,
  tag: null,
  query: "",
  offset: 0,
  limit: 50,
};

const EMPTY_FACETS: BriefFacets = {
  categories: [],
  source_types: [],
  sources: [],
  tags: [],
};

const SYNC_POLL_INTERVAL_MS = 1000;

export function useDailyBrief() {
  const [brief, setBrief] = useState<DailyBriefResponse | null>(null);
  const [briefDates, setBriefDates] = useState<BriefDateBucket[]>([]);
  const [datesTimezone, setDatesTimezone] = useState<string>("UTC");
  const [latestRun, setLatestRun] = useState<SyncRun | null>(null);
  const [filters, setFilters] = useState<BriefFilters>(DEFAULT_FILTERS);
  const [selectedArticleId, setSelectedArticleId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSyncSubmitting, setIsSyncSubmitting] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const hasLoadedOnceRef = useRef(false);
  const filtersRef = useRef(filters);
  const selectedArticleIdRef = useRef(selectedArticleId);
  const lastPolledCuratedRef = useRef(0);

  filtersRef.current = filters;
  selectedArticleIdRef.current = selectedArticleId;

  const isSyncing = isSyncSubmitting || latestRun?.status === "running";

  const loadBrief = useCallback(
    async (activeFilters: BriefFilters, signal?: AbortSignal): Promise<void> => {
      if (!hasLoadedOnceRef.current) {
        setIsLoading(true);
      }
      try {
        const [briefPayload, datesPayload, syncPayload] = await Promise.all([
          fetchDailyBrief(activeFilters, signal),
          fetchBriefDates(signal),
          fetchLatestSyncRun(signal),
        ]);
        if (signal?.aborted || !mountedRef.current) return;
        hasLoadedOnceRef.current = true;
        setBrief(briefPayload);
        setBriefDates(datesPayload.dates);
        setDatesTimezone(datesPayload.timezone);
        setLatestRun(syncPayload.run);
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
              : "Unable to load Daily Brief.",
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
    void loadBrief(filters, controller.signal);

    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [filters, loadBrief]);

  const activeRunningId = latestRun?.status === "running" ? latestRun.id : null;

  useEffect(() => {
    if (!activeRunningId) {
      return;
    }

    let cancelled = false;
    let timerId: number | undefined;

    const pollOnce = async () => {
      try {
        const syncPayload = await fetchLatestSyncRun();
        if (cancelled || !mountedRef.current) {
          return;
        }

        if (!syncPayload.run || syncPayload.run.status !== "running") {
          const [updatedBrief, updatedDates] = await Promise.all([
            fetchDailyBrief(filtersRef.current),
            fetchBriefDates(),
          ]);
          if (cancelled || !mountedRef.current) {
            return;
          }
          setSyncNotice(null);
          setLatestRun(syncPayload.run);
          setBrief(updatedBrief);
          setBriefDates(updatedDates.dates);
          setDatesTimezone(updatedDates.timezone);
          if (
            selectedArticleIdRef.current &&
            !updatedBrief.articles.some((item) => item.id === selectedArticleIdRef.current)
          ) {
            setSelectedArticleId(null);
          }
          return;
        }

        setLatestRun(syncPayload.run);
        if (syncPayload.run.curated_count > lastPolledCuratedRef.current) {
          lastPolledCuratedRef.current = syncPayload.run.curated_count;
          const [updatedBrief, updatedDates] = await Promise.all([
            fetchDailyBrief(filtersRef.current),
            fetchBriefDates(),
          ]);
          if (cancelled || !mountedRef.current) {
            return;
          }
          setBrief(updatedBrief);
          setBriefDates(updatedDates.dates);
          setDatesTimezone(updatedDates.timezone);
        }
      } catch {
        // Ignore transient poll hiccups while a run is active; retry on next tick.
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
    await loadBrief(filters);
  }, [filters, loadBrief]);

  const syncNow = useCallback(async (): Promise<void> => {
    if (isSyncSubmitting || latestRun?.status === "running") {
      return;
    }
    setIsSyncSubmitting(true);
    setErrorMessage(null);
    setSyncNotice(null);
    try {
      const syncResult = await triggerManualSync();
      if (!mountedRef.current) return;
      lastPolledCuratedRef.current = syncResult.run.curated_count;
      setLatestRun(syncResult.run);

      if (syncResult.already_running && syncResult.run.status === "running") {
        setSyncNotice("Sync is already in progress. Showing live progress for the active run.");
        return;
      }
      if (syncResult.run.status === "running") {
        return;
      }

      const [updatedBrief, updatedDates] = await Promise.all([
        fetchDailyBrief(filtersRef.current),
        fetchBriefDates(),
      ]);
      if (!mountedRef.current) return;
      setBrief(updatedBrief);
      setBriefDates(updatedDates.dates);
      setDatesTimezone(updatedDates.timezone);
      if (
        selectedArticleId &&
        !updatedBrief.articles.some((item) => item.id === selectedArticleId)
      ) {
        setSelectedArticleId(null);
      }
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      if (error instanceof ApiProblemError) {
        setErrorMessage(error.problem.detail);
      } else {
        setErrorMessage(error instanceof Error ? error.message : "Sync failed.");
      }
    } finally {
      if (mountedRef.current) {
        setIsSyncSubmitting(false);
      }
    }
  }, [filters, isSyncSubmitting, latestRun?.status, selectedArticleId]);

  const setDate = useCallback((date: string | null) => {
    setFilters((prev) => ({ ...prev, date, offset: 0 }));
  }, []);

  const setCategory = useCallback((category: string | null) => {
    setFilters((prev) => ({ ...prev, category, sourceId: null, offset: 0 }));
  }, []);

  const setSourceType = useCallback((sourceType: string | null) => {
    setFilters((prev) => ({ ...prev, sourceType, sourceId: null, offset: 0 }));
  }, []);

  const setSourceId = useCallback((sourceId: string | null) => {
    setFilters((prev) => ({ ...prev, sourceId, offset: 0 }));
  }, []);

  const setTag = useCallback((tag: string | null) => {
    setFilters((prev) => ({ ...prev, tag, offset: 0 }));
  }, []);

  const setQuery = useCallback((query: string) => {
    setFilters((prev) => ({ ...prev, query, offset: 0 }));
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
        filters.date ||
          filters.category ||
          filters.sourceType ||
          filters.sourceId ||
          filters.tag ||
          filters.query.trim(),
      ),
    [filters],
  );

  const articles: ArticleSummary[] = brief?.articles ?? [];
  const facets: BriefFacets = brief?.facets ?? EMPTY_FACETS;
  const selectedArticle =
    articles.find((article) => article.id === selectedArticleId) ?? null;

  return {
    brief,
    briefDates,
    datesTimezone: brief?.timezone ?? datesTimezone,
    facets,
    filters,
    hasActiveFilters,
    articles,
    latestRun,
    selectedArticle,
    selectedArticleId,
    selectArticle: setSelectedArticleId,
    setDate,
    setCategory,
    setSourceType,
    setSourceId,
    setTag,
    setQuery,
    setOffset,
    resetFilters,
    isLoading,
    isSyncing,
    syncNotice,
    errorMessage,
    reload,
    syncNow,
  };
}
