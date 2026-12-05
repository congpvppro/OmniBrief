import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  deleteScraperCredentials,
  fetchScraperCredentials,
  saveScraperCredentials,
} from "./api";
import type {
  ScraperCredentialItem,
  ScraperProvider,
  UpsertScraperCredentialPayload,
} from "./types";

function extractErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiProblemError) {
    return error.problem.detail;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

export function useScraperCredentials(shouldLoad: boolean) {
  const [credentials, setCredentials] = useState<ScraperCredentialItem[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [savingProvider, setSavingProvider] = useState<ScraperProvider | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadCredentials = useCallback(async (signal?: AbortSignal): Promise<void> => {
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const response = await fetchScraperCredentials(signal);
      if (signal?.aborted || !mountedRef.current) return;
      setCredentials(response.credentials);
    } catch (error: unknown) {
      if (signal?.aborted || !mountedRef.current) return;
      setErrorMessage(extractErrorMessage(error, "Unable to load scraper authentication status."));
    } finally {
      if (!signal?.aborted && mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!shouldLoad) return;
    const controller = new AbortController();
    void loadCredentials(controller.signal);
    return () => {
      controller.abort();
    };
  }, [shouldLoad, loadCredentials]);

  const saveProvider = useCallback(
    async (
      provider: ScraperProvider,
      payload: UpsertScraperCredentialPayload,
    ): Promise<boolean> => {
      setSavingProvider(provider);
      setErrorMessage(null);
      setStatusMessage(null);
      try {
        const updated = await saveScraperCredentials(provider, payload);
        if (!mountedRef.current) return false;
        setCredentials((prev) => {
          const exists = prev.some((item) => item.provider === provider);
          if (!exists) {
            return [...prev, updated];
          }
          return prev.map((item) => (item.provider === provider ? updated : item));
        });
        setStatusMessage(
          provider === "x"
            ? "X session cookies encrypted and saved."
            : "Reddit session cookies encrypted and saved.",
        );
        return true;
      } catch (error: unknown) {
        if (!mountedRef.current) return false;
        setErrorMessage(extractErrorMessage(error, "Unable to save scraper credentials."));
        return false;
      } finally {
        if (mountedRef.current) {
          setSavingProvider(null);
        }
      }
    },
    [],
  );

  const removeProvider = useCallback(async (provider: ScraperProvider): Promise<void> => {
    setSavingProvider(provider);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await deleteScraperCredentials(provider);
      if (!mountedRef.current) return;
      setCredentials((prev) =>
        prev.map((item) =>
          item.provider === provider
            ? {
                ...item,
                status: "not_configured",
                status_detail: null,
                cookie_count: 0,
                last_verified_at: null,
                updated_at: null,
              }
            : item,
        ),
      );
      setStatusMessage(
        provider === "x" ? "X session cookies removed." : "Reddit session cookies removed.",
      );
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      setErrorMessage(extractErrorMessage(error, "Unable to remove scraper credentials."));
    } finally {
      if (mountedRef.current) {
        setSavingProvider(null);
      }
    }
  }, []);

  const clearError = useCallback(() => {
    setErrorMessage(null);
  }, []);

  const clearStatus = useCallback(() => {
    setStatusMessage(null);
  }, []);

  return {
    credentials,
    isLoading,
    savingProvider,
    errorMessage,
    statusMessage,
    saveProvider,
    removeProvider,
    reload: loadCredentials,
    clearError,
    clearStatus,
  };
}
