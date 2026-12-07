import { Pencil, Plus, Trash2, X } from "lucide-react";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import type {
  BoardDefinition,
  CreateJobWatchPayload,
  JobWatch,
  StarterAtsPreset,
  UpdateJobWatchPayload,
} from "./types";
import { formatBoardName, formatDateLabel } from "./utils";

interface JobWatchesModalProps {
  isOpen: boolean;
  watches: JobWatch[];
  boards: BoardDefinition[];
  atsPresets: StarterAtsPreset[];
  isSubmitting: boolean;
  pendingWatchId: string | null;
  errorMessage: string | null;
  onClearError: () => void;
  onCreateWatch: (payload: CreateJobWatchPayload) => Promise<boolean>;
  onUpdateWatch: (watchId: string, payload: UpdateJobWatchPayload) => Promise<boolean>;
  onToggleWatch: (watch: JobWatch) => Promise<boolean>;
  onDeleteWatch: (watchId: string) => Promise<boolean>;
  onClose: () => void;
}

function parseListInput(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function JobWatchesModal({
  isOpen,
  watches,
  boards,
  atsPresets,
  isSubmitting,
  pendingWatchId,
  errorMessage,
  onClearError,
  onCreateWatch,
  onUpdateWatch,
  onToggleWatch,
  onDeleteWatch,
  onClose,
}: JobWatchesModalProps) {
  const [editingWatchId, setEditingWatchId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [keywordsText, setKeywordsText] = useState("");
  const [location, setLocation] = useState("");
  const [country, setCountry] = useState("Vietnam");
  const [includeRemote, setIncludeRemote] = useState(true);
  const [selectedBoards, setSelectedBoards] = useState<string[]>(["linkedin", "indeed"]);
  const [atsUrlsText, setAtsUrlsText] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);

  const nameInputRef = useRef<HTMLInputElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const wasOpenRef = useRef(false);

  const defaultBoards = useMemo(() => {
    const enabled = boards.filter((b) => b.enabled_by_default).map((b) => b.id);
    return enabled.length > 0 ? enabled : ["linkedin", "indeed"];
  }, [boards]);

  const availableBoardOptions = useMemo(() => {
    const map = new Map<string, string>();
    for (const board of boards) {
      map.set(board.id, board.name);
    }
    for (const id of selectedBoards) {
      if (!map.has(id)) {
        map.set(id, formatBoardName(id));
      }
    }
    return Array.from(map.entries()).map(([id, label]) => ({ id, label }));
  }, [boards, selectedBoards]);

  function resetForm(nextBoards: string[]): void {
    setEditingWatchId(null);
    setName("");
    setKeywordsText("");
    setLocation("");
    setCountry("Vietnam");
    setIncludeRemote(true);
    setSelectedBoards(nextBoards);
    setAtsUrlsText("");
    setLocalError(null);
  }

  useEffect(() => {
    if (isOpen && !wasOpenRef.current) {
      previousFocusRef.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      wasOpenRef.current = true;
      resetForm(defaultBoards);
      nameInputRef.current?.focus();
    } else if (!isOpen && wasOpenRef.current) {
      wasOpenRef.current = false;
      resetForm(defaultBoards);
      onClearError();
      previousFocusRef.current?.focus();
      previousFocusRef.current = null;
    }
  }, [defaultBoards, isOpen, onClearError]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) {
    return null;
  }

  function startEditing(watch: JobWatch): void {
    setEditingWatchId(watch.id);
    setName(watch.name);
    setKeywordsText(watch.keywords.join(", "));
    setLocation(watch.location ?? "");
    setCountry(watch.country);
    setIncludeRemote(watch.include_remote);
    setSelectedBoards(watch.enabled_boards.length > 0 ? [...watch.enabled_boards] : defaultBoards);
    setAtsUrlsText(watch.ats_urls.join("\n"));
    setLocalError(null);
    onClearError();
    nameInputRef.current?.focus();
  }

  function toggleBoard(boardId: string): void {
    setSelectedBoards((prev) =>
      prev.includes(boardId) ? prev.filter((item) => item !== boardId) : [...prev, boardId],
    );
  }

  function addPresetAtsUrl(url: string): void {
    const existing = parseListInput(atsUrlsText);
    if (!existing.includes(url)) {
      setAtsUrlsText([...existing, url].join("\n"));
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setLocalError(null);
    onClearError();

    const trimmedName = name.trim();
    const keywords = parseListInput(keywordsText);
    const atsUrls = parseListInput(atsUrlsText);

    if (!trimmedName) {
      setLocalError("Job Watch name is required.");
      return;
    }
    if (keywords.length === 0 && atsUrls.length === 0) {
      setLocalError("Provide at least one search keyword or ATS board URL.");
      return;
    }
    if (selectedBoards.length === 0) {
      setLocalError("Select at least one Job Board.");
      return;
    }

    const payload: CreateJobWatchPayload = {
      name: trimmedName,
      keywords,
      location: location.trim() ? location.trim() : null,
      country: country.trim() || "Vietnam",
      include_remote: includeRemote,
      enabled_boards: selectedBoards,
      ats_urls: atsUrls,
    };

    const ok = editingWatchId
      ? await onUpdateWatch(editingWatchId, payload)
      : await onCreateWatch(payload);
    if (ok) {
      resetForm(defaultBoards);
    }
  }

  const combinedError = localError ?? errorMessage;
  const enabledCount = watches.filter((item) => item.is_enabled).length;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ backgroundColor: "rgba(18, 18, 16, 0.72)" }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="job-watches-dialog-title"
        className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-xl border overflow-hidden"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          color: "var(--ink-primary)",
        }}
      >
        {/* Header */}
        <div
          className="flex items-center justify-between gap-4 px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div>
            <h2
              id="job-watches-dialog-title"
              className="font-editorial text-[22px] font-medium m-0"
            >
              Job Watches
            </h2>
            <p className="font-mono-tech text-[13px] mt-1 mb-0" style={{ color: "var(--ink-muted)" }}>
              {enabledCount} enabled · {watches.length} total
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close job watches"
            className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px]"
          >
            <X size={15} aria-hidden="true" />
            <span>Close</span>
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-6 space-y-6">
          <form
            onSubmit={(event) => void handleSubmit(event)}
            className="p-4 rounded-md border space-y-4"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="flex items-center justify-between gap-2">
              <p className="text-[14px] font-medium m-0">
                {editingWatchId ? "Edit Job Watch" : "Add Job Watch"}
              </p>
              {editingWatchId && (
                <button
                  type="button"
                  onClick={() => resetForm(defaultBoards)}
                  className="text-[13px] underline cursor-pointer bg-transparent border-0"
                  style={{ color: "var(--ink-muted)" }}
                >
                  Cancel edit
                </button>
              )}
            </div>

            {combinedError && (
              <div
                role="alert"
                className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
                style={{
                  backgroundColor: "var(--danger-soft)",
                  borderColor: "var(--danger)",
                  color: "var(--danger)",
                }}
              >
                <span>{combinedError}</span>
                <button
                  type="button"
                  onClick={() => {
                    setLocalError(null);
                    onClearError();
                  }}
                  aria-label="Dismiss watch error"
                  className="text-[13px] underline cursor-pointer bg-transparent border-0"
                  style={{ color: "var(--danger)" }}
                >
                  Dismiss
                </button>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor="watch-name-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Watch name
                </label>
                <input
                  ref={nameInputRef}
                  id="watch-name-input"
                  type="text"
                  required
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="AI & Backend Vietnam"
                  className="w-full px-3 py-2 rounded-md border text-[14px]"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
              </div>

              <div>
                <label
                  htmlFor="watch-keywords-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Keywords (comma-separated)
                </label>
                <input
                  id="watch-keywords-input"
                  type="text"
                  value={keywordsText}
                  onChange={(event) => setKeywordsText(event.target.value)}
                  placeholder="AI Engineer, Backend Engineer"
                  className="w-full px-3 py-2 rounded-md border text-[14px]"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor="watch-location-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Location (optional)
                </label>
                <input
                  id="watch-location-input"
                  type="text"
                  value={location}
                  onChange={(event) => setLocation(event.target.value)}
                  placeholder="Ho Chi Minh City"
                  className="w-full px-3 py-2 rounded-md border text-[14px]"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
              </div>

              <div>
                <label
                  htmlFor="watch-country-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Country
                </label>
                <input
                  id="watch-country-input"
                  type="text"
                  value={country}
                  onChange={(event) => setCountry(event.target.value)}
                  placeholder="Vietnam"
                  className="w-full px-3 py-2 rounded-md border text-[14px]"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
              </div>
            </div>

            <div className="space-y-2">
              <span
                className="block text-[13px] font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                Enabled Job Boards
              </span>
              <div className="flex flex-wrap gap-2">
                {availableBoardOptions.map((board) => {
                  const checked = selectedBoards.includes(board.id);
                  return (
                    <label
                      key={board.id}
                      className="inline-flex items-center gap-2 px-2.5 py-1.5 rounded-md border text-[13px] cursor-pointer"
                      style={{
                        backgroundColor: checked ? "var(--accent-soft)" : "var(--bg-surface)",
                        borderColor: checked ? "var(--accent)" : "var(--border-hairline)",
                        color: checked ? "var(--accent)" : "var(--ink-secondary)",
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleBoard(board.id)}
                        className="accent-[var(--accent)]"
                      />
                      <span>{board.label}</span>
                    </label>
                  );
                })}
              </div>
            </div>

            <label className="inline-flex items-center gap-2 text-[13px] cursor-pointer">
              <input
                type="checkbox"
                checked={includeRemote}
                onChange={(event) => setIncludeRemote(event.target.checked)}
                className="accent-[var(--accent)]"
              />
              <span style={{ color: "var(--ink-secondary)" }}>Include Global Remote roles</span>
            </label>

            <div className="space-y-1.5">
              <label
                htmlFor="watch-ats-urls-input"
                className="block text-[13px] font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                Custom ATS Company URLs (one per line)
              </label>
              <textarea
                id="watch-ats-urls-input"
                rows={2}
                value={atsUrlsText}
                onChange={(event) => setAtsUrlsText(event.target.value)}
                placeholder="https://boards.greenhouse.io/anthropic"
                className="w-full px-3 py-2 rounded-md border text-[13px] font-mono-tech"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              />
              {atsPresets.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <span className="text-[12px]" style={{ color: "var(--ink-muted)" }}>
                    Starter presets:
                  </span>
                  {atsPresets.slice(0, 4).map((preset) => (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => addPresetAtsUrl(preset.ats_url)}
                      className="font-mono-tech text-[11px] px-2 py-0.5 rounded border cursor-pointer"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-secondary)",
                      }}
                    >
                      + {preset.company}
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="flex justify-end">
              <button
                type="submit"
                disabled={isSubmitting}
                className="ob-btn ob-btn-primary"
              >
                <Plus size={15} aria-hidden="true" />
                <span>
                  {isSubmitting
                    ? editingWatchId
                      ? "Saving..."
                      : "Adding..."
                    : editingWatchId
                      ? "Save Watch"
                      : "Add Watch"}
                </span>
              </button>
            </div>
          </form>

          {watches.length === 0 ? (
            <div
              className="p-4 rounded-md border"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <p className="text-[14px] m-0" style={{ color: "var(--ink-muted)" }}>
                No Job Watches configured yet.
              </p>
            </div>
          ) : (
            <ul className="space-y-2.5 list-none p-0 m-0">
              {watches.map((watch) => {
                const isRowPending = pendingWatchId === watch.id;
                const lastScanned = formatDateLabel(watch.last_scanned_at);
                return (
                  <li
                    key={watch.id}
                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3.5 rounded-md border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[14px] font-medium">{watch.name}</span>
                        <span
                          className="font-mono-tech text-[12px] px-2 py-0.5 rounded border"
                          style={{
                            backgroundColor: "var(--bg-surface)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-muted)",
                          }}
                        >
                          {watch.location ?? "Any location"} · {watch.country}
                        </span>
                        {watch.include_remote && (
                          <span
                            className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded border"
                            style={{
                              backgroundColor: "var(--accent-soft)",
                              borderColor: "var(--accent)",
                              color: "var(--accent)",
                            }}
                          >
                            Remote
                          </span>
                        )}
                      </div>

                      {watch.keywords.length > 0 && (
                        <p
                          className="font-mono-tech text-[12px] m-0"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          Keywords: {watch.keywords.join(", ")}
                        </p>
                      )}

                      <p
                        className="font-mono-tech text-[12px] m-0"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        Boards: {watch.enabled_boards.map(formatBoardName).join(", ")}
                        {watch.ats_urls.length > 0 ? ` · ${watch.ats_urls.length} ATS URL(s)` : ""}
                        {lastScanned ? ` · Scanned ${lastScanned}` : ""}
                      </p>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={watch.is_enabled}
                        aria-label={`Toggle ${watch.name}`}
                        disabled={isRowPending}
                        onClick={() => void onToggleWatch(watch)}
                        className="ob-btn min-h-[34px] px-3 text-[13px] border"
                        style={{
                          backgroundColor: watch.is_enabled
                            ? "var(--accent-soft)"
                            : "transparent",
                          borderColor: watch.is_enabled
                            ? "var(--accent)"
                            : "var(--border-hairline)",
                          color: watch.is_enabled ? "var(--accent)" : "var(--ink-muted)",
                        }}
                      >
                        {watch.is_enabled ? "Enabled" : "Paused"}
                      </button>

                      <button
                        type="button"
                        aria-label={`Edit ${watch.name}`}
                        disabled={isRowPending}
                        onClick={() => startEditing(watch)}
                        className="ob-btn ob-btn-secondary min-h-[34px] px-2.5 text-[13px]"
                      >
                        <Pencil size={13} aria-hidden="true" />
                        <span>Edit</span>
                      </button>

                      <button
                        type="button"
                        aria-label={`Delete ${watch.name}`}
                        disabled={isRowPending}
                        onClick={() => void onDeleteWatch(watch.id)}
                        className="ob-btn ob-btn-secondary min-h-[34px] px-2.5 text-[13px]"
                      >
                        <Trash2 size={13} aria-hidden="true" />
                        <span>Delete</span>
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}
