import { useCallback, useEffect, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import type { LoginCredentials, OwnerSession } from "../../shared/api/types";
import { fetchCurrentOwner, loginOwner, logoutOwner } from "./api";

type AuthState =
  | { status: "loading"; actor: null }
  | { status: "unauthenticated"; actor: null }
  | { status: "authenticated"; actor: OwnerSession };

export function useAuth() {
  const [state, setState] = useState<AuthState>({ status: "loading", actor: null });
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    fetchCurrentOwner(controller.signal)
      .then((actor) => {
        setErrorMessage(null);
        setState({ status: "authenticated", actor });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        if (error instanceof ApiProblemError && error.problem.status === 401) {
          setState({ status: "unauthenticated", actor: null });
          return;
        }
        setErrorMessage(
          error instanceof Error ? error.message : "Unable to verify session with OmniBrief API.",
        );
        setState({ status: "unauthenticated", actor: null });
      });

    return () => controller.abort();
  }, []);

  const submitLogin = useCallback(async (credentials: LoginCredentials): Promise<void> => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      const actor = await loginOwner(credentials);
      setState({ status: "authenticated", actor });
    } catch (error: unknown) {
      if (error instanceof ApiProblemError) {
        setErrorMessage(error.problem.detail);
      } else {
        setErrorMessage(error instanceof Error ? error.message : "Sign in failed.");
      }
    } finally {
      setIsSubmitting(false);
    }
  }, []);

  const signOut = useCallback(async (): Promise<void> => {
    setIsSubmitting(true);
    setErrorMessage(null);
    try {
      await logoutOwner();
      setState({ status: "unauthenticated", actor: null });
    } catch (error: unknown) {
      setErrorMessage(error instanceof Error ? error.message : "Unable to sign out.");
    } finally {
      setIsSubmitting(false);
    }
  }, []);

  return {
    status: state.status,
    actor: state.actor,
    errorMessage,
    isSubmitting,
    submitLogin,
    signOut,
  };
}
