import { KeyRound, Plus, ShieldAlert, ShieldCheck, Trash2, X } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { fetchScraperCredentials } from "./api";
import type {
  ConfigurableSourceType,
  ScraperCookieInput,
  ScraperCredentialItem,
  SourceItem,
} from "./types";
import { useScraperCredentials } from "./useScraperCredentials";
import { useSources } from "./useSources";

interface SourcesModalProps {
  isOpen: boolean;
  onClose: () => void;
}

type ModalTab = "sources" | "credentials";

const SOURCE_TYPE_CONFIG: Record<
  ConfigurableSourceType,
  {
    label: string;
    defaultCategory: string;
    urlLabel: string;
    placeholder: string;
  }
> = {
  rss: {
    label: "RSS",
    defaultCategory: "Custom RSS",
    urlLabel: "RSS URL",
    placeholder: "https://example.com/rss.xml",
  },
  youtube: {
    label: "YouTube",
    defaultCategory: "AI Video",
    urlLabel: "YouTube Channel URL",
    placeholder: "https://www.youtube.com/channel/UC...",
  },
  reddit: {
    label: "Reddit",
    defaultCategory: "Reddit Discussions",
    urlLabel: "Subreddit URL",
    placeholder: "r/LocalLLaMA or https://www.reddit.com/r/MachineLearning",
  },
  x_kol: {
    label: "X Builders (KOL)",
    defaultCategory: "X KOL",
    urlLabel: "X Profile URL",
    placeholder: "@karpathy or https://x.com/karpathy",
  },
};

const DEFAULT_CATEGORIES = new Set(
  Object.values(SOURCE_TYPE_CONFIG).map((item) => item.defaultCategory),
);

function parseCookieJsonInput(rawJson: string): ScraperCookieInput[] {
  const parsed: unknown = JSON.parse(rawJson);
  const items = Array.isArray(parsed) ? parsed : [parsed];
  const valid: ScraperCookieInput[] = [];
  for (const entry of items) {
    if (
      typeof entry === "object" &&
      entry !== null &&
      "name" in entry &&
      "value" in entry &&
      typeof entry.name === "string" &&
      typeof entry.value === "string" &&
      entry.name.trim() &&
      entry.value.trim()
    ) {
      valid.push({
        name: entry.name.trim(),
        value: entry.value.trim(),
        ...("domain" in entry && typeof entry.domain === "string" && entry.domain.trim()
          ? { domain: entry.domain.trim() }
          : {}),
        ...("path" in entry && typeof entry.path === "string" && entry.path.trim()
          ? { path: entry.path.trim() }
          : {}),
      });
    }
  }
  return valid;
}

function getCredentialBadge(item: ScraperCredentialItem): {
  label: string;
  bg: string;
  border: string;
  color: string;
} {
  if (item.status === "connected") {
    return {
      label: "Connected",
      bg: "var(--accent-soft)",
      border: "var(--accent)",
      color: "var(--accent)",
    };
  }
  if (item.status === "reauth_required") {
    return {
      label: "Re-auth Required",
      bg: "var(--danger-soft)",
      border: "var(--danger)",
      color: "var(--danger)",
    };
  }
  return {
    label: "Not Configured",
    bg: "var(--bg-surface)",
    border: "var(--border-hairline)",
    color: "var(--ink-muted)",
  };
}

export function SourcesModal({ isOpen, onClose }: SourcesModalProps) {
  const [activeTab, setActiveTab] = useState<ModalTab>("sources");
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

  const {
    credentials,
    isLoading: isLoadingCredentials,
    savingProvider,
    isInteractiveLoggingIn,
    errorMessage: credentialError,
    statusMessage: credentialStatus,
    saveProvider,
    removeProvider,
    signInWithBrowser,
    clearError: clearCredentialError,
  } = useScraperCredentials(isOpen && activeTab === "credentials");

  const [sourceType, setSourceType] = useState<ConfigurableSourceType>("rss");
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [category, setCategory] = useState("Custom RSS");
  const [xAuthToken, setXAuthToken] = useState("");
  const [xCt0, setXCt0] = useState("");
  const [redditCookieJson, setRedditCookieJson] = useState("");
  const [redditParseError, setRedditParseError] = useState<string | null>(null);
  const [xAuthPromptVisible, setXAuthPromptVisible] = useState(false);
  const nameInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!isOpen) {
      setXAuthPromptVisible(false);
      return;
    }
    setActiveTab("sources");
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen || activeTab !== "sources") return;
    nameInputRef.current?.focus();
  }, [isOpen, activeTab]);

  useEffect(() => {
    if (!isOpen) return;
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
  const activeTypeConfig = SOURCE_TYPE_CONFIG[sourceType];
  const xCredential = credentials.find((item) => item.provider === "x") ?? {
    provider: "x" as const,
    status: "not_configured" as const,
    status_detail: null,
    cookie_count: 0,
    last_verified_at: null,
    updated_at: null,
  };
  const redditCredential = credentials.find((item) => item.provider === "reddit") ?? {
    provider: "reddit" as const,
    status: "not_configured" as const,
    status_detail: null,
    cookie_count: 0,
    last_verified_at: null,
    updated_at: null,
  };

  const handleChangeSourceType = (nextType: ConfigurableSourceType) => {
    setSourceType(nextType);
    if (!category.trim() || DEFAULT_CATEGORIES.has(category.trim())) {
      setCategory(SOURCE_TYPE_CONFIG[nextType].defaultCategory);
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const ok = await addSource({
      name: name.trim(),
      url: url.trim(),
      category: category.trim() || activeTypeConfig.defaultCategory,
      ...(sourceType !== "rss" ? { source_type: sourceType } : {}),
    });
    if (ok) {
      setName("");
      setUrl("");
      setCategory(activeTypeConfig.defaultCategory);
    }
  };

  const handleToggleSource = async (source: SourceItem) => {
    const enablingXSource = source.source_type === "x_kol" && !source.is_enabled;
    await toggleSource(source);
    if (enablingXSource) {
      try {
        const credsResponse = await fetchScraperCredentials();
        const xCred = credsResponse.credentials.find((item) => item.provider === "x");
        setXAuthPromptVisible(!xCred || xCred.status !== "connected");
      } catch {
        // Leave source toggle intact if credential check fails transiently.
      }
    }
  };

  const handleSaveX = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const ok = await saveProvider("x", {
      auth_token: xAuthToken.trim(),
      ct0: xCt0.trim(),
    });
    if (ok) {
      setXAuthToken("");
      setXCt0("");
      setXAuthPromptVisible(false);
    }
  };

  const handleInteractiveXLogin = async () => {
    const ok = await signInWithBrowser();
    if (ok) {
      setXAuthPromptVisible(false);
    }
  };

  const handleSaveReddit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setRedditParseError(null);
    let parsedCookies: ScraperCookieInput[];
    try {
      parsedCookies = parseCookieJsonInput(redditCookieJson);
    } catch {
      setRedditParseError("Please enter valid JSON cookie objects with name and value.");
      return;
    }
    if (parsedCookies.length === 0) {
      setRedditParseError("Provide at least one cookie entry containing name and value.");
      return;
    }
    const ok = await saveProvider("reddit", { cookies: parsedCookies });
    if (ok) {
      setRedditCookieJson("");
    }
  };

  const xBadge = getCredentialBadge(xCredential);
  const redditBadge = getCredentialBadge(redditCredential);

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
        aria-labelledby="sources-dialog-title"
        className="w-full max-w-2xl max-h-[88vh] flex flex-col rounded-xl border overflow-hidden"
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
            <h2 id="sources-dialog-title" className="font-editorial text-[22px] font-medium m-0">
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

        {/* Modal Tabs */}
        <div
          role="tablist"
          aria-label="Sources management tabs"
          className="flex items-center gap-2 px-6 py-2.5 border-b"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "sources"}
            onClick={() => setActiveTab("sources")}
            className="min-h-[34px] px-3 rounded-md border text-[13px] font-medium cursor-pointer"
            style={{
              backgroundColor: activeTab === "sources" ? "var(--accent-soft)" : "transparent",
              borderColor:
                activeTab === "sources" ? "var(--accent)" : "var(--border-hairline)",
              color: activeTab === "sources" ? "var(--accent)" : "var(--ink-secondary)",
            }}
          >
            Sources
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "credentials"}
            onClick={() => setActiveTab("credentials")}
            className="inline-flex items-center gap-1.5 min-h-[34px] px-3 rounded-md border text-[13px] font-medium cursor-pointer"
            style={{
              backgroundColor:
                activeTab === "credentials" ? "var(--accent-soft)" : "transparent",
              borderColor:
                activeTab === "credentials" ? "var(--accent)" : "var(--border-hairline)",
              color: activeTab === "credentials" ? "var(--accent)" : "var(--ink-secondary)",
            }}
          >
            <KeyRound size={14} aria-hidden="true" />
            <span>Scraper Auth</span>
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-6 space-y-6">
          {activeTab === "sources" ? (
            <>
              <form
                onSubmit={(event) => void handleSubmit(event)}
                className="p-4 rounded-md border space-y-3"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-[14px] font-medium m-0">Add custom Source</p>
                  <div className="flex items-center gap-2">
                    <label
                      htmlFor="source-type-select"
                      className="text-[13px]"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      Source type
                    </label>
                    <select
                      id="source-type-select"
                      aria-label="Source type"
                      value={sourceType}
                      onChange={(event) =>
                        handleChangeSourceType(event.target.value as ConfigurableSourceType)
                      }
                      className="px-2.5 py-1.5 rounded-md border text-[13px]"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-primary)",
                      }}
                    >
                      <option value="rss">RSS</option>
                      <option value="youtube">YouTube</option>
                      <option value="reddit">Reddit</option>
                      <option value="x_kol">X Builders (KOL)</option>
                    </select>
                  </div>
                </div>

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
                      placeholder={activeTypeConfig.defaultCategory}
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
                    {activeTypeConfig.urlLabel}
                  </label>
                  <div className="flex flex-col sm:flex-row gap-2.5">
                    <input
                      id="source-url-input"
                      type="text"
                      inputMode="url"
                      required
                      value={url}
                      onChange={(event) => setUrl(event.target.value)}
                      placeholder={activeTypeConfig.placeholder}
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

              {xAuthPromptVisible && (
                <div
                  role="status"
                  className="flex flex-wrap items-center justify-between gap-3 p-3.5 rounded-md border text-[13px]"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    borderColor: "var(--accent)",
                    color: "var(--ink-primary)",
                  }}
                >
                  <span>
                    X Builders sources need X session cookies before Sync Now can fetch posts.
                  </span>
                  <button
                    type="button"
                    onClick={() => setActiveTab("credentials")}
                    className="ob-btn ob-btn-primary min-h-[32px] px-3 text-[13px]"
                  >
                    Configure X Login
                  </button>
                </div>
              )}

              {isLoading ? (
                <p
                  className="font-mono-tech text-[13px] m-0"
                  role="status"
                  style={{ color: "var(--ink-muted)" }}
                >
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
                                backgroundColor: source.is_custom
                                  ? "var(--accent-soft)"
                                  : "var(--bg-surface)",
                                borderColor: source.is_custom
                                  ? "var(--accent)"
                                  : "var(--border-hairline)",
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
                            onClick={() => void handleToggleSource(source)}
                            className="ob-btn min-h-[36px] px-3 text-[13px] border"
                            style={{
                              backgroundColor: source.is_enabled
                                ? "var(--accent-soft)"
                                : "transparent",
                              borderColor: source.is_enabled
                                ? "var(--accent)"
                                : "var(--border-hairline)",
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
            </>
          ) : (
            <div role="tabpanel" aria-label="Scraper Auth" className="space-y-4">
              <p className="text-[13px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
                Cookies are encrypted symmetrically on the server before storage and are never sent
                back to the browser. Configure X session cookies to enable Playwright KOL scraping,
                or optional Reddit cookies if fallback scraping encounters login walls.
              </p>

              {(credentialError || redditParseError) && (
                <div
                  role="alert"
                  className="flex items-center justify-between gap-3 p-3 rounded-md border text-[13px]"
                  style={{
                    backgroundColor: "var(--danger-soft)",
                    borderColor: "var(--danger)",
                    color: "var(--danger)",
                  }}
                >
                  <span>{redditParseError ?? credentialError}</span>
                  <button
                    type="button"
                    onClick={() => {
                      setRedditParseError(null);
                      clearCredentialError();
                    }}
                    className="text-[13px] underline cursor-pointer bg-transparent border-0"
                    style={{ color: "var(--danger)" }}
                  >
                    Dismiss
                  </button>
                </div>
              )}

              {credentialStatus && (
                <div
                  role="status"
                  className="p-3 rounded-md border text-[13px]"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    borderColor: "var(--accent)",
                    color: "var(--accent)",
                  }}
                >
                  {credentialStatus}
                </div>
              )}

              {isLoadingCredentials ? (
                <p className="font-mono-tech text-[13px] m-0" style={{ color: "var(--ink-muted)" }}>
                  Loading scraper credentials...
                </p>
              ) : (
                <div className="space-y-4">
                  {/* X (Twitter) Cookies Card */}
                  <form
                    onSubmit={(event) => void handleSaveX(event)}
                    className="p-4 rounded-md border space-y-3"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {xCredential.status === "reauth_required" ? (
                          <ShieldAlert size={16} style={{ color: "var(--danger)" }} />
                        ) : (
                          <ShieldCheck size={16} style={{ color: xBadge.color }} />
                        )}
                        <h3 className="text-[15px] font-medium m-0">X (Twitter) Builders</h3>
                      </div>
                      <span
                        className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: xBadge.bg,
                          borderColor: xBadge.border,
                          color: xBadge.color,
                        }}
                      >
                        {xBadge.label}
                      </span>
                    </div>

                    {xCredential.status === "reauth_required" && xCredential.status_detail && (
                      <p className="text-[13px] m-0" style={{ color: "var(--danger)" }}>
                        {xCredential.status_detail}
                      </p>
                    )}

                    {xCredential.cookie_count > 0 && (
                      <p
                        className="font-mono-tech text-[13px] m-0"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        {xCredential.cookie_count} cookies stored
                      </p>
                    )}

                    <div
                      className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-md border"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <span className="text-[13px]" style={{ color: "var(--ink-secondary)" }}>
                        Sign in locally via Chromium without copying cookies manually:
                      </span>
                      <button
                        type="button"
                        disabled={isInteractiveLoggingIn || savingProvider === "x"}
                        onClick={() => void handleInteractiveXLogin()}
                        className="ob-btn ob-btn-secondary text-[13px]"
                      >
                        {isInteractiveLoggingIn
                          ? "Waiting for X login..."
                          : "Sign in to X (Open Browser)"}
                      </button>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <div>
                        <label
                          htmlFor="x-auth-token-input"
                          className="block text-[13px] font-medium mb-1.5"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          auth_token
                        </label>
                        <input
                          id="x-auth-token-input"
                          type="password"
                          required
                          autoComplete="off"
                          value={xAuthToken}
                          onChange={(event) => setXAuthToken(event.target.value)}
                          placeholder="Paste X auth_token cookie"
                          className="w-full px-3 py-2 rounded-md border text-[13px] font-mono-tech"
                          style={{
                            backgroundColor: "var(--bg-surface)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-primary)",
                          }}
                        />
                      </div>

                      <div>
                        <label
                          htmlFor="x-ct0-input"
                          className="block text-[13px] font-medium mb-1.5"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          ct0
                        </label>
                        <input
                          id="x-ct0-input"
                          type="password"
                          required
                          autoComplete="off"
                          value={xCt0}
                          onChange={(event) => setXCt0(event.target.value)}
                          placeholder="Paste X ct0 CSRF cookie"
                          className="w-full px-3 py-2 rounded-md border text-[13px] font-mono-tech"
                          style={{
                            backgroundColor: "var(--bg-surface)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-primary)",
                          }}
                        />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="submit"
                        disabled={savingProvider === "x"}
                        className="ob-btn ob-btn-primary text-[13px]"
                      >
                        {savingProvider === "x" ? "Saving..." : "Save X Cookies"}
                      </button>

                      {xCredential.status !== "not_configured" && (
                        <button
                          type="button"
                          disabled={savingProvider === "x"}
                          onClick={() => void removeProvider("x")}
                          className="ob-btn ob-btn-secondary text-[13px]"
                        >
                          Remove X Cookies
                        </button>
                      )}
                    </div>
                  </form>

                  {/* Reddit Optional Fallback Cookies Card */}
                  <form
                    onSubmit={(event) => void handleSaveReddit(event)}
                    className="p-4 rounded-md border space-y-3"
                    style={{
                      backgroundColor: "var(--bg-canvas)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        {redditCredential.status === "reauth_required" ? (
                          <ShieldAlert size={16} style={{ color: "var(--danger)" }} />
                        ) : (
                          <ShieldCheck size={16} style={{ color: redditBadge.color }} />
                        )}
                        <h3 className="text-[15px] font-medium m-0">Reddit Fallback (Optional)</h3>
                      </div>
                      <span
                        className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
                        style={{
                          backgroundColor: redditBadge.bg,
                          borderColor: redditBadge.border,
                          color: redditBadge.color,
                        }}
                      >
                        {redditBadge.label}
                      </span>
                    </div>

                    {redditCredential.status === "reauth_required" &&
                      redditCredential.status_detail && (
                        <p className="text-[13px] m-0" style={{ color: "var(--danger)" }}>
                          {redditCredential.status_detail}
                        </p>
                      )}

                    <div>
                      <label
                        htmlFor="reddit-cookies-input"
                        className="block text-[13px] font-medium mb-1.5"
                        style={{ color: "var(--ink-secondary)" }}
                      >
                        Reddit cookie JSON
                      </label>
                      <textarea
                        id="reddit-cookies-input"
                        rows={2}
                        value={redditCookieJson}
                        onChange={(event) => setRedditCookieJson(event.target.value)}
                        placeholder='[{"name": "reddit_session", "value": "..."}]'
                        className="w-full px-3 py-2 rounded-md border text-[13px] font-mono-tech"
                        style={{
                          backgroundColor: "var(--bg-surface)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-primary)",
                        }}
                      />
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="submit"
                        disabled={savingProvider === "reddit"}
                        className="ob-btn ob-btn-secondary text-[13px]"
                      >
                        {savingProvider === "reddit" ? "Saving..." : "Save Reddit Cookies"}
                      </button>

                      {redditCredential.status !== "not_configured" && (
                        <button
                          type="button"
                          disabled={savingProvider === "reddit"}
                          onClick={() => void removeProvider("reddit")}
                          className="ob-btn ob-btn-secondary text-[13px]"
                        >
                          Remove Reddit Cookies
                        </button>
                      )}
                    </div>
                  </form>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
