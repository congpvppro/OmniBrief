import { useCallback, useEffect, useRef, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  disconnectGmail,
  fetchEmailConnection,
  startGmailOAuth,
  upgradeGmailOAuth,
} from "./api";
import type { EmailConnection } from "./types";

function toErrorMessage(error: unknown): string {
  if (error instanceof ApiProblemError) {
    return error.problem.detail;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "Unable to load Gmail connection status.";
}

export function useEmailConnection() {
  const [connection, setConnection] = useState<EmailConnection | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const mountedRef = useRef(true);

  const load = useCallback(async (signal?: AbortSignal) => {
    setIsLoading(true);
    try {
      const payload = await fetchEmailConnection(signal);
      if (signal?.aborted || !mountedRef.current) return;
      setConnection(payload);
      setErrorMessage(null);
    } catch (error) {
      if (signal?.aborted || !mountedRef.current) return;
      setErrorMessage(toErrorMessage(error));
    } finally {
      if (!signal?.aborted && mountedRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    void load(controller.signal);
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, [load]);

  const reload = useCallback(async () => {
    await load();
  }, [load]);

  const connectGmail = useCallback(async () => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const { authorize_url } = await startGmailOAuth();
      window.location.assign(authorize_url);
    } catch (error) {
      if (mountedRef.current) {
        setErrorMessage(toErrorMessage(error));
        setIsSubmitting(false);
      }
    }
  }, []);

  const upgradeGmailWrite = useCallback(async () => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const { authorize_url } = await upgradeGmailOAuth();
      window.location.assign(authorize_url);
    } catch (error) {
      if (mountedRef.current) {
        setErrorMessage(toErrorMessage(error));
        setIsSubmitting(false);
      }
    }
  }, []);

  const disconnect = useCallback(async (purgeData: boolean): Promise<boolean> => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const updated = await disconnectGmail(purgeData);
      if (mountedRef.current) {
        setConnection(updated);
      }
      return true;
    } catch (error) {
      if (mountedRef.current) {
        setErrorMessage(toErrorMessage(error));
      }
      return false;
    } finally {
      if (mountedRef.current) {
        setIsSubmitting(false);
      }
    }
  }, []);

  return {
    connection,
    isLoading,
    isSubmitting,
    errorMessage,
    reload,
    connectGmail,
    upgradeGmailWrite,
    disconnect,
  };
}
