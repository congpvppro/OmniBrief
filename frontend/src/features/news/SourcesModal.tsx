import { Plus, Trash2, X } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { useSources } from "./useSources";

interface SourcesModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export function SourcesModal({ isOpen, onClose }: SourcesModalProps) {
  const {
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
  } = useSources(isOpen);

  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [category, setCategory] = useState("Custom RSS");
  const nameInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    nameInputRef.current?.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, onClose]);

  if (!isOpen) {
    return null;
  }

  const enabledCount = sources.filter((item) => item.is_enabled).length;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const ok = await addSource({
      name: name.trim(),
      url: url.trim(),
      category: category.trim() || "Custom RSS",
    });
    if (ok) {
      setName("");
      setUrl("");
      setCategory("Custom RSS");
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ backgroundColor: "rgba(9, 9, 11, 0.72)" }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="sources-dialog-title"
        className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-lg border overflow-hidden"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          color: "var(--ink-primary)",
        }}
      >
        <div
          className="flex items-center justify-between gap-4 px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div>
            <h2 id="sources-dialog-title" className="text-[18px] font-semibold m-0">
              Sources
            </h2>
            <p className="font-mono-tech text-[13px] mt-1 mb-0" style={{ color: "var(--ink-muted)" }}>
              {enabledCount} enabled · {sources.length} total
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close sources"
            className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px]"
          >
            <X size={15} aria-hidden="true" />
            <span>Close</span>
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-6 space-y-6">
          <form
            onSubmit={(event) => void handleSubmit(event)}
            className="p-4 rounded-md border space-y-3"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <p className="text-[14px] font-medium m-0">Add custom RSS Source</p>

            {errorMessage && (
              <div
                role="alert"
                className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px] leading-snug"
                style={{
                  backgroundColor: "var(--danger-soft)",
                  borderColor: "var(--danger)",
                  color: "var(--danger)",
                }}
              >
                <span>{errorMessage}</span>
                <button
                  type="button"
                  onClick={clearError}
                  aria-label="Dismiss error"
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
                  htmlFor="source-name-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Source name
                </label>
                <input
                  ref={nameInputRef}
                  id="source-name-input"
                  type="text"
                  required
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="Anthropic Engineering"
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
                  htmlFor="source-category-input"
                  className="block text-[13px] font-medium mb-1.5"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  Category
                </label>
                <input
                  id="source-category-input"
                  type="text"
                  value={category}
                  onChange={(event) => setCategory(event.target.value)}
                  placeholder="Custom RSS"
                  className="w-full px-3 py-2 rounded-md border text-[14px]"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
              </div>
            </div>

            <div>
              <label
                htmlFor="source-url-input"
                className="block text-[13px] font-medium mb-1.5"
                style={{ color: "var(--ink-secondary)" }}
              >
                RSS URL
              </label>
              <div className="flex flex-col sm:flex-row gap-2.5">
                <input
                  id="source-url-input"
                  type="text"
                  inputMode="url"
                  required
                  value={url}
                  onChange={(event) => setUrl(event.target.value)}
                  placeholder="https://example.com/rss.xml"
                  className="flex-1 px-3 py-2 rounded-md border text-[14px] font-mono-tech"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--ink-primary)",
                  }}
                />
                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="ob-btn ob-btn-primary shrink-0"
                >
                  <Plus size={15} aria-hidden="true" />
                  <span>{isSubmitting ? "Adding..." : "Add Source"}</span>
                </button>
              </div>
            </div>
          </form>

          {isLoading ? (
            <p className="font-mono-tech text-[13px] m-0" role="status" style={{ color: "var(--ink-muted)" }}>
              Loading Sources...
            </p>
          ) : sources.length === 0 ? (
            <div
              className="p-4 rounded-md border flex items-center justify-between gap-3"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <p className="text-[14px] m-0" style={{ color: "var(--ink-muted)" }}>
                No Sources configured yet.
              </p>
              <button
                type="button"
                onClick={() => void reload()}
                className="ob-btn ob-btn-secondary min-h-[34px] px-3 text-[13px]"
              >
                Reload
              </button>
            </div>
          ) : (
            <ul className="space-y-2.5 list-none p-0 m-0">
              {sources.map((source) => {
                const isRowPending = pendingSourceId === source.id;
                return (
                  <li
                    key={source.id}
                    className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3.5 rounded-md border"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[14px] font-medium">{source.name}</span>
                        <span
                          className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
                          style={{
                            backgroundColor: source.is_custom ? "var(--accent-soft)" : "var(--bg-surface)",
                            borderColor: source.is_custom ? "var(--accent)" : "var(--border-hairline)",
                            color: source.is_custom ? "var(--accent)" : "var(--ink-muted)",
                          }}
                        >
                          {source.is_custom ? "Custom" : source.category}
                        </span>
                      </div>
                      <p
                        className="font-mono-tech text-[13px] m-0 break-all"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        {source.url}
                      </p>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={source.is_enabled}
                        aria-label={`Toggle ${source.name}`}
                        disabled={isRowPending}
                        onClick={() => void toggleSource(source)}
                        className="ob-btn min-h-[36px] px-3 text-[13px] border"
                        style={{
                          backgroundColor: source.is_enabled ? "var(--accent-soft)" : "transparent",
                          borderColor: source.is_enabled ? "var(--accent)" : "var(--border-hairline)",
                          color: source.is_enabled ? "var(--accent)" : "var(--ink-muted)",
                        }}
                      >
                        {source.is_enabled ? "Enabled" : "Paused"}
                      </button>

                      <button
                        type="button"
                        aria-label={`Remove ${source.name}`}
                        disabled={isRowPending}
                        onClick={() => void removeSource(source.id)}
                        className="ob-btn ob-btn-secondary min-h-[36px] px-3 text-[13px]"
                      >
                        <Trash2 size={14} aria-hidden="true" />
                        <span>Remove</span>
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
