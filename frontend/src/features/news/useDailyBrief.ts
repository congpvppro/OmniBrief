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

export function useDailyBrief() {
  const [brief, setBrief] = useState<DailyBriefResponse | null>(null);
  const [briefDates, setBriefDates] = useState<BriefDateBucket[]>([]);
  const [datesTimezone, setDatesTimezone] = useState<string>("UTC");
  const [latestRun, setLatestRun] = useState<SyncRun | null>(null);
  const [filters, setFilters] = useState<BriefFilters>(DEFAULT_FILTERS);
  const [selectedArticleId, setSelectedArticleId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSyncing, setIsSyncing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const hasLoadedOnceRef = useRef(false);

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

  const reload = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    await loadBrief(filters);
  }, [filters, loadBrief]);

  const syncNow = useCallback(async (): Promise<void> => {
    setIsSyncing(true);
    setErrorMessage(null);
    try {
      const syncResult = await triggerManualSync();
      const [updatedBrief, updatedDates] = await Promise.all([
        fetchDailyBrief(filters),
        fetchBriefDates(),
      ]);
      if (!mountedRef.current) return;
      setLatestRun(syncResult.run);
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
        setIsSyncing(false);
      }
    }
  }, [filters, selectedArticleId]);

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
    errorMessage,
    reload,
    syncNow,
  };
}
