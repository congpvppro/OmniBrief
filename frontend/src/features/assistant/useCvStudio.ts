import { useCallback, useEffect, useState } from "react";
import { ApiProblemError } from "../../shared/api/client";
import {
  deleteMasterCv,
  deleteTailoredCv,
  getMasterCv,
  listTailoredCvs,
  uploadMasterCvPdf,
  upsertMasterCv,
} from "./api";
import type { MasterCv, TailoredCv } from "./types";

function extractError(err: unknown, fallback: string): string {
  if (err instanceof ApiProblemError) {
    return err.problem.detail;
  }
  if (err instanceof Error && err.message.trim().length > 0) {
    return err.message;
  }
  return fallback;
}

export function useCvStudio(enabled: boolean) {
  const [masterCv, setMasterCv] = useState<MasterCv | null>(null);
  const [tailoredCvs, setTailoredCvs] = useState<TailoredCv[]>([]);
  const [selectedTailoredId, setSelectedTailoredId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isUploadingPdf, setIsUploadingPdf] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setIsLoading(true);
    try {
      const [loadedMaster, loadedTailored] = await Promise.all([getMasterCv(), listTailoredCvs()]);
      setMasterCv(loadedMaster);
      setTailoredCvs(loadedTailored);
      setSelectedTailoredId((prev) => {
        if (prev && loadedTailored.some((item) => item.id === prev)) {
          return prev;
        }
        return loadedTailored.length > 0 ? loadedTailored[0].id : null;
      });
      setErrorMessage(null);
    } catch (err) {
      setErrorMessage(extractError(err, "Unable to load Master CV and Tailored CVs."));
    } finally {
      setIsLoading(false);
    }
  }, []);

  const refreshTailoredCvs = useCallback(async () => {
    try {
      const loaded = await listTailoredCvs();
      setTailoredCvs(loaded);
      if (loaded.length > 0) {
        setSelectedTailoredId(loaded[0].id);
      }
    } catch (err) {
      setErrorMessage(extractError(err, "Unable to refresh Tailored CVs."));
    }
  }, []);

  useEffect(() => {
    if (enabled) {
      void loadAll();
    }
  }, [enabled, loadAll]);

  const saveMasterCvText = useCallback(
    async (options: { title: string; content_markdown: string; source_format?: "markdown" | "text" }) => {
      setIsSaving(true);
      setStatusMessage(null);
      setErrorMessage(null);
      try {
        const saved = await upsertMasterCv({
          title: options.title,
          content_markdown: options.content_markdown,
          source_format: options.source_format ?? "markdown",
        });
        setMasterCv(saved);
        setStatusMessage("Master CV saved and indexed cleanly.");
        return saved;
      } catch (err) {
        setErrorMessage(extractError(err, "Unable to save Master CV."));
        return null;
      } finally {
        setIsSaving(false);
      }
    },
    [],
  );

  const uploadPdf = useCallback(async (file: File, title?: string) => {
    setIsUploadingPdf(true);
    setStatusMessage(null);
    setErrorMessage(null);
    try {
      const saved = await uploadMasterCvPdf({ file, title });
      setMasterCv(saved);
      setStatusMessage(`Extracted text from ${saved.source_filename ?? file.name} into Master CV.`);
      return saved;
    } catch (err) {
      setErrorMessage(extractError(err, "Unable to extract text from uploaded PDF."));
      return null;
    } finally {
      setIsUploadingPdf(false);
    }
  }, []);

  const removeMasterCv = useCallback(async () => {
    setIsSaving(true);
    setStatusMessage(null);
    setErrorMessage(null);
    try {
      await deleteMasterCv();
      setMasterCv(null);
      setTailoredCvs([]);
      setSelectedTailoredId(null);
      setStatusMessage("Master CV deleted.");
    } catch (err) {
      setErrorMessage(extractError(err, "Unable to delete Master CV."));
    } finally {
      setIsSaving(false);
    }
  }, []);

  const removeTailoredCv = useCallback(
    async (tailoredCvId: string) => {
      setErrorMessage(null);
      try {
        await deleteTailoredCv(tailoredCvId);
        const remaining = tailoredCvs.filter((item) => item.id !== tailoredCvId);
        setTailoredCvs(remaining);
        if (selectedTailoredId === tailoredCvId) {
          setSelectedTailoredId(remaining.length > 0 ? remaining[0].id : null);
        }
      } catch (err) {
        setErrorMessage(extractError(err, "Unable to delete Tailored CV."));
      }
    },
    [selectedTailoredId, tailoredCvs],
  );

  const selectedTailored =
    tailoredCvs.find((item) => item.id === selectedTailoredId) ?? tailoredCvs[0] ?? null;

  return {
    masterCv,
    tailoredCvs,
    selectedTailored,
    selectedTailoredId,
    setSelectedTailoredId,
    isLoading,
    isSaving,
    isUploadingPdf,
    statusMessage,
    errorMessage,
    loadAll,
    refreshTailoredCvs,
    saveMasterCvText,
    uploadPdf,
    removeMasterCv,
    removeTailoredCv,
  };
}

