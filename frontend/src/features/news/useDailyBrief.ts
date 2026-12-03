import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import { fetchDailyBrief, fetchLatestSyncRun, triggerManualSync } from "./api";
import type { ArticleSummary, DailyBriefResponse, SyncRun } from "./types";

export function useDailyBrief() {
  const [brief, setBrief] = useState<DailyBriefResponse | null>(null);
  const [latestRun, setLatestRun] = useState<SyncRun | null>(null);
  const [selectedArticleId, setSelectedArticleId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSyncing, setIsSyncing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);

  const loadBrief = useCallback(async (signal?: AbortSignal): Promise<void> => {
    setIsLoading(true);
    try {
      const [briefPayload, syncPayload] = await Promise.all([
        fetchDailyBrief(signal),
        fetchLatestSyncRun(signal),
      ]);
      if (signal?.aborted || !mountedRef.current) return;
      setBrief(briefPayload);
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
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void loadBrief(controller.signal);

    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [loadBrief]);

  const reload = useCallback(async (): Promise<void> => {
    await loadBrief();
  }, [loadBrief]);

  const syncNow = useCallback(async (): Promise<void> => {
    setIsSyncing(true);
    setErrorMessage(null);
    try {
      const syncResult = await triggerManualSync();
      const updatedBrief = await fetchDailyBrief();
      if (!mountedRef.current) return;
      setLatestRun(syncResult.run);
      setBrief(updatedBrief);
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
  }, [selectedArticleId]);

  const articles: ArticleSummary[] = brief?.articles ?? [];
  const selectedArticle =
    articles.find((article) => article.id === selectedArticleId) ?? null;

  return {
    brief,
    articles,
    latestRun,
    selectedArticle,
    selectedArticleId,
    selectArticle: setSelectedArticleId,
    isLoading,
    isSyncing,
    errorMessage,
    reload,
    syncNow,
  };
}
