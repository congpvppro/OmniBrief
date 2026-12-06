import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import { createSource, deleteSource, fetchSources, updateSource } from "./api";
import type { CreateSourcePayload, SourceItem } from "./types";

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiProblemError) {
    return error.problem.detail;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

export function useSources(isOpen: boolean) {
  const [sources, setSources] = useState<SourceItem[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [pendingSourceId, setPendingSourceId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadSources = useCallback(async (signal?: AbortSignal): Promise<void> => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const response = await fetchSources(signal);
      if (signal?.aborted || !mountedRef.current) return;
      setSources(response.sources);
    } catch (error: unknown) {
      if (signal?.aborted || !mountedRef.current) return;
      setErrorMessage(extractErrorMessage(error, "Unable to load Sources."));
    } finally {
      if (!signal?.aborted && mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    const controller = new AbortController();
    void loadSources(controller.signal);
    return () => {
      controller.abort();
    };
  }, [isOpen, loadSources]);

  const addSource = useCallback(async (payload: CreateSourcePayload): Promise<boolean> => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const created = await createSource(payload);
      if (!mountedRef.current) return false;
      setSources((prev) =>
        [...prev, created].sort((a, b) => a.name.localeCompare(b.name)),
      );
      return true;
    } catch (error: unknown) {
      if (!mountedRef.current) return false;
      setErrorMessage(extractErrorMessage(error, "Unable to add Source."));
      return false;
    } finally {
      if (mountedRef.current) {
        setIsSubmitting(false);
      }
    }
  }, []);

  const toggleSource = useCallback(async (source: SourceItem): Promise<void> => {
    setPendingSourceId(source.id);
    setErrorMessage(null);
    try {
      const updated = await updateSource(source.id, { is_enabled: !source.is_enabled });
      if (!mountedRef.current) return;
      setSources((prev) => prev.map((item) => (item.id === source.id ? updated : item)));
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(error, "Unable to update Source."));
    } finally {
      if (mountedRef.current) {
        setPendingSourceId(null);
      }
    }
  }, []);

  const removeSource = useCallback(async (sourceId: string): Promise<void> => {
    setPendingSourceId(sourceId);
    setErrorMessage(null);
    try {
      await deleteSource(sourceId);
      if (!mountedRef.current) return;
      setSources((prev) => prev.filter((item) => item.id !== sourceId));
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(error, "Unable to remove Source."));
    } finally {
      if (mountedRef.current) {
        setPendingSourceId(null);
      }
    }
  }, []);

  const reload = useCallback(async (): Promise<void> => {
    await loadSources();
  }, [loadSources]);

  const clearError = useCallback(() => {
    setErrorMessage(null);
  }, []);

  return {
    sources,
    isLoading,
    isSubmitting,
    pendingSourceId,
    errorMessage,
    addSource,
    toggleSource,
    removeSource,
    reload,
    clearError,
  };
}
