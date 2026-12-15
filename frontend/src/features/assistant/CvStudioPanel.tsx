import {
  CheckCircle2,
  Copy,
  FileText,
  Loader2,
  Lock,
  Sparkles,
  Trash2,
  Upload,
} from "lucide-react";
import { useEffect, useState } from "react";
import type { ChangeEvent, FormEvent } from "react";
import type { MasterCv, TailoredCv } from "./types";

interface CvStudioPanelProps {
  masterCv: MasterCv | null;
  tailoredCvs: TailoredCv[];
  selectedTailored: TailoredCv | null;
  isLoading: boolean;
  isSaving: boolean;
  isUploadingPdf: boolean;
  statusMessage: string | null;
  errorMessage: string | null;
  onSelectTailored: (tailoredCvId: string) => void;
  onSaveMasterCv: (options: {
    title: string;
    content_markdown: string;
    source_format?: "markdown" | "text";
  }) => Promise<MasterCv | null>;
  onUploadPdf: (file: File, title?: string) => Promise<MasterCv | null>;
  onDeleteMasterCv: () => Promise<void>;
  onDeleteTailoredCv: (tailoredCvId: string) => Promise<void>;
  onAskMatchInChat: () => void;
}

export function CvStudioPanel({
  masterCv,
  tailoredCvs,
  selectedTailored,
  isLoading,
  isSaving,
  isUploadingPdf,
  statusMessage,
  errorMessage,
  onSelectTailored,
  onSaveMasterCv,
  onUploadPdf,
  onDeleteMasterCv,
  onDeleteTailoredCv,
  onAskMatchInChat,
}: CvStudioPanelProps) {
  const [title, setTitle] = useState(masterCv?.title ?? "Master CV");
  const [content, setContent] = useState(masterCv?.content_markdown ?? "");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  useEffect(() => {
    setTitle(masterCv?.title ?? "Master CV");
    setContent(masterCv?.content_markdown ?? "");
  }, [masterCv]);

  const handleSave = async (event: FormEvent) => {
    event.preventDefault();
    if (!content.trim() || isSaving) {
      return;
    }
    await onSaveMasterCv({
      title: title.trim() || "Master CV",
      content_markdown: content,
      source_format: "markdown",
    });
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) {
      return;
    }
    await onUploadPdf(file, title.trim() || undefined);
  };

  const handleCopyMarkdown = async (item: TailoredCv) => {
    try {
      await navigator.clipboard.writeText(item.tailored_markdown);
      setCopiedId(item.id);
      window.setTimeout(() => setCopiedId((prev) => (prev === item.id ? null : prev)), 2000);
    } catch {
      // Ignore clipboard failures in restricted environments
    }
  };

  return (
    <div
      data-testid="cv-studio-panel"
      className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden"
    >
      {/* Left Column: Immutable Master CV Editor & PDF Upload */}
      <section
        aria-label="Master CV"
        className="w-full lg:w-[46%] shrink-0 border-b lg:border-b-0 lg:border-r p-5 overflow-y-auto space-y-4"
        style={{
          borderColor: "var(--border-hairline)",
          backgroundColor: "var(--bg-rail)",
        }}
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <FileText size={17} aria-hidden="true" style={{ color: "var(--accent)" }} />
              <h2 className="font-editorial text-[20px] font-medium">Master CV</h2>
            </div>
            <p className="text-[12px] mt-0.5" style={{ color: "var(--ink-secondary)" }}>
              Single source of truth. Upload a PDF or maintain clean Markdown below.
            </p>
          </div>
          <span
            className="inline-flex items-center gap-1 font-mono-tech text-[11px] px-2 py-1 rounded border"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-secondary)",
            }}
          >
            <Lock size={11} aria-hidden="true" style={{ color: "var(--accent)" }} />
            <span>Read-only for Assistant</span>
          </span>
        </div>

        {statusMessage && (
          <div
            role="status"
            className="px-3 py-2 rounded-md border flex items-center gap-2 text-[12px]"
            style={{
              backgroundColor: "var(--accent-soft)",
              borderColor: "var(--accent)",
              color: "var(--ink-primary)",
            }}
          >
            <CheckCircle2 size={14} aria-hidden="true" style={{ color: "var(--accent)" }} />
            <span>{statusMessage}</span>
          </div>
        )}

        {errorMessage && (
          <div
            role="alert"
            className="px-3 py-2 rounded-md border text-[12px]"
            style={{
              backgroundColor: "var(--danger-soft)",
              borderColor: "var(--danger)",
              color: "var(--ink-primary)",
            }}
          >
            {errorMessage}
          </div>
        )}

        {masterCv && (
          <div
            data-testid="master-cv-meta"
            className="rounded-md border px-3 py-2.5 flex flex-wrap items-center gap-2 text-[12px]"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <span
              className="font-mono-tech text-[11px] uppercase px-1.5 py-0.5 rounded"
              style={{ backgroundColor: "var(--accent-soft)", color: "var(--accent)" }}
            >
              {masterCv.source_format}
            </span>
            {masterCv.source_filename && (
              <span className="truncate max-w-[180px]" style={{ color: "var(--ink-secondary)" }}>
                {masterCv.source_filename}
              </span>
            )}
            <span className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
              hash: {masterCv.content_hash.slice(0, 10)}
            </span>
          </div>
        )}

        {/* PDF Upload Control */}
        <div
          className="rounded-lg border p-3.5 flex flex-wrap items-center justify-between gap-3"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="min-w-0">
            <p className="text-[13px] font-medium">Import from PDF</p>
            <p className="text-[11px]" style={{ color: "var(--ink-muted)" }}>
              Extracts selectable text into your editable Master CV (max 10 MB, 30 pages).
            </p>
          </div>
          <label className="ob-btn ob-btn-secondary text-[12px] px-3 py-1.5 cursor-pointer">
            {isUploadingPdf ? (
              <Loader2 size={14} className="animate-spin" aria-hidden="true" />
            ) : (
              <Upload size={14} aria-hidden="true" />
            )}
            <span>{isUploadingPdf ? "Extracting..." : "Upload PDF"}</span>
            <input
              type="file"
              accept="application/pdf,.pdf"
              aria-label="Upload Master CV PDF"
              disabled={isUploadingPdf || isSaving}
              onChange={(e) => void handleFileChange(e)}
              className="sr-only"
            />
          </label>
        </div>

        {/* Markdown / Text Form */}
        <form onSubmit={(e) => void handleSave(e)} className="space-y-3">
          <div>
            <label
              htmlFor="master-cv-title"
              className="block text-[11px] font-medium uppercase tracking-wider mb-1"
              style={{ color: "var(--ink-muted)" }}
            >
              CV Title
            </label>
            <input
              id="master-cv-title"
              aria-label="Master CV Title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              disabled={isSaving || isLoading}
              className="w-full rounded-md border px-3 py-2 text-[13px] focus:outline-none"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-strong)",
                color: "var(--ink-primary)",
              }}
            />
          </div>

          <div>
            <label
              htmlFor="master-cv-content"
              className="block text-[11px] font-medium uppercase tracking-wider mb-1"
              style={{ color: "var(--ink-muted)" }}
            >
              Master CV Markdown / Plain Text
            </label>
            <textarea
              id="master-cv-content"
              aria-label="Master CV Content"
              rows={12}
              placeholder="Paste your CV in Markdown or upload a PDF above..."
              value={content}
              onChange={(e) => setContent(e.target.value)}
              disabled={isSaving || isLoading}
              className="w-full rounded-md border px-3 py-2.5 text-[13px] font-mono-tech leading-relaxed focus:outline-none"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-strong)",
                color: "var(--ink-primary)",
              }}
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <button
                type="submit"
                disabled={isSaving || isUploadingPdf || content.trim().length === 0}
                className="ob-btn ob-btn-primary text-[13px] px-4 py-2"
              >
                {isSaving ? "Saving..." : "Save Master CV"}
              </button>
              <button
                type="button"
                onClick={onAskMatchInChat}
                className="ob-btn ob-btn-secondary text-[13px] px-3 py-2"
              >
                <Sparkles size={14} aria-hidden="true" />
                <span>Run CV Match in Chat</span>
              </button>
            </div>
            {masterCv && (
              <button
                type="button"
                onClick={() => void onDeleteMasterCv()}
                disabled={isSaving}
                className="ob-btn ob-btn-secondary text-[12px] px-2.5 py-1.5"
                style={{ color: "var(--danger)" }}
              >
                <Trash2 size={13} aria-hidden="true" />
                <span>Delete</span>
              </button>
            )}
          </div>
        </form>
      </section>

      {/* Right Column: Tailored CVs, Match Analysis & Grounded Diffs */}
      <section
        aria-label="Tailored CVs and Diff Preview"
        className="flex-1 min-w-0 p-5 overflow-y-auto space-y-4"
        style={{ backgroundColor: "var(--bg-canvas)" }}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-editorial text-[20px] font-medium">
              Tailored CVs &amp; Grounded Diffs
            </h2>
            <p className="text-[12px] mt-0.5" style={{ color: "var(--ink-secondary)" }}>
              Job-specific adaptations derived from your Master CV without altering it.
            </p>
          </div>
          <span className="font-mono-tech text-[12px]" style={{ color: "var(--ink-muted)" }}>
            {tailoredCvs.length} snapshot{tailoredCvs.length === 1 ? "" : "s"}
          </span>
        </div>

        {isLoading ? (
          <div className="flex items-center gap-2 text-[13px]" style={{ color: "var(--ink-muted)" }}>
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />
            <span>Loading CV Studio...</span>
          </div>
        ) : tailoredCvs.length === 0 || !selectedTailored ? (
          <div
            className="rounded-lg border p-6 text-center space-y-2"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <p className="text-[14px] font-medium">No Tailored CVs yet</p>
            <p className="text-[13px]" style={{ color: "var(--ink-secondary)" }}>
              Save your Master CV on the left, then ask the Assistant in Chat to analyze CV Match or
              tailor your CV for a Job Posting.
            </p>
          </div>
        ) : (
          <div className="space-y-4">
            {/* Selector Strip */}
            <div className="flex flex-wrap gap-2">
              {tailoredCvs.map((item) => {
                const active = item.id === selectedTailored.id;
                return (
                  <div key={item.id} className="inline-flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => onSelectTailored(item.id)}
                      aria-current={active ? "true" : undefined}
                      className="px-3 py-1.5 rounded-md border text-[12px] cursor-pointer"
                      style={
                        active
                          ? {
                              backgroundColor: "var(--accent-soft)",
                              borderColor: "var(--accent)",
                              color: "var(--ink-primary)",
                            }
                          : {
                              backgroundColor: "var(--bg-surface)",
                              borderColor: "var(--border-hairline)",
                              color: "var(--ink-secondary)",
                            }
                      }
                    >
                      <span className="font-medium">{item.job_title}</span>
                      <span style={{ color: "var(--ink-muted)" }}> · {item.company}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => void onDeleteTailoredCv(item.id)}
                      aria-label={`Delete Tailored CV ${item.job_title}`}
                      className="p-1.5 rounded border cursor-pointer"
                      style={{
                        borderColor: "var(--border-hairline)",
                        color: "var(--ink-muted)",
                      }}
                    >
                      <Trash2 size={13} aria-hidden="true" />
                    </button>
                  </div>
                );
              })}
            </div>

            {/* Match Score & Gaps Summary */}
            <div
              data-testid="tailored-cv-match-summary"
              className="rounded-lg border p-4 space-y-3"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-[15px] font-medium">
                    {selectedTailored.job_title} — {selectedTailored.company}
                  </h3>
                  <p className="font-mono-tech text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    Derived from Master CV hash {selectedTailored.master_cv_hash.slice(0, 10)}
                  </p>
                </div>
                <span
                  className="font-mono-tech text-[13px] font-medium px-2.5 py-1 rounded"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    color: "var(--accent)",
                  }}
                >
                  Match Score: {selectedTailored.match_summary.overall_score}%
                </span>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <p
                    className="text-[11px] font-medium uppercase tracking-wider"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Matched Evidence ({selectedTailored.match_summary.matched_requirements.length})
                  </p>
                  {selectedTailored.match_summary.matched_requirements.map((m, idx) => (
                    <div
                      key={`${m.requirement}-${idx}`}
                      className="rounded border p-2 text-[12px]"
                      style={{
                        backgroundColor: "var(--bg-elevated)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <p className="font-medium">{m.requirement}</p>
                      <p className="text-[11px] mt-0.5" style={{ color: "var(--ink-secondary)" }}>
                        {m.cv_evidence}
                      </p>
                    </div>
                  ))}
                </div>

                <div className="space-y-1.5">
                  <p
                    className="text-[11px] font-medium uppercase tracking-wider"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    Missing Gaps ({selectedTailored.match_summary.gaps.length})
                  </p>
                  {selectedTailored.match_summary.gaps.length === 0 ? (
                    <p className="text-[12px]" style={{ color: "var(--ink-muted)" }}>
                      No unverified requirement gaps detected.
                    </p>
                  ) : (
                    selectedTailored.match_summary.gaps.map((g, idx) => (
                      <div
                        key={`${g.requirement}-${idx}`}
                        className="rounded border p-2 text-[12px]"
                        style={{
                          backgroundColor: "var(--danger-soft)",
                          borderColor: "var(--border-hairline)",
                        }}
                      >
                        <p className="font-medium">{g.requirement}</p>
                        <p className="text-[11px] mt-0.5" style={{ color: "var(--ink-secondary)" }}>
                          {g.reason}
                        </p>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>

            {/* Structured Diff List */}
            <div data-testid="tailored-cv-diffs" className="space-y-2.5">
              <h3
                className="text-[12px] font-medium uppercase tracking-wider"
                style={{ color: "var(--ink-muted)" }}
              >
                Structured Diff &amp; Rationale ({selectedTailored.diffs.length})
              </h3>
              {selectedTailored.diffs.map((diff, idx) => (
                <div
                  key={`${diff.section}-${idx}`}
                  data-testid="cv-diff-card"
                  className="rounded-lg border p-3.5 space-y-2"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[13px] font-medium">{diff.section}</span>
                    <div className="flex items-center gap-1.5">
                      <span
                        className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded"
                        style={{
                          backgroundColor: "var(--bg-elevated)",
                          color: "var(--ink-secondary)",
                        }}
                      >
                        {diff.change_type}
                      </span>
                      <span
                        className="font-mono-tech text-[11px] px-1.5 py-0.5 rounded"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          color: "var(--accent)",
                        }}
                      >
                        grounded: {diff.grounded_in}
                      </span>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-[12px]">
                    <div
                      className="rounded p-2 border"
                      style={{
                        backgroundColor: "var(--bg-rail)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <p className="font-mono-tech text-[10px] uppercase mb-1" style={{ color: "var(--ink-muted)" }}>
                        Before
                      </p>
                      <p className="whitespace-pre-wrap">{diff.before}</p>
                    </div>
                    <div
                      className="rounded p-2 border"
                      style={{
                        backgroundColor: "var(--accent-soft)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <p className="font-mono-tech text-[10px] uppercase mb-1" style={{ color: "var(--accent)" }}>
                        After
                      </p>
                      <p className="whitespace-pre-wrap">{diff.after}</p>
                    </div>
                  </div>
                  <p className="text-[12px]" style={{ color: "var(--ink-secondary)" }}>
                    {diff.rationale}
                  </p>
                </div>
              ))}
            </div>

            {/* Tailored Markdown Output */}
            <div
              data-testid="tailored-cv-markdown-preview"
              className="rounded-lg border p-4 space-y-2.5"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-[12px] font-medium uppercase tracking-wider" style={{ color: "var(--ink-muted)" }}>
                  Tailored CV Markdown Preview
                </h3>
                <button
                  type="button"
                  onClick={() => void handleCopyMarkdown(selectedTailored)}
                  className="ob-btn ob-btn-secondary text-[12px] px-2.5 py-1"
                >
                  <Copy size={13} aria-hidden="true" />
                  <span>{copiedId === selectedTailored.id ? "Copied" : "Copy Markdown"}</span>
                </button>
              </div>
              <pre
                className="rounded border p-3 text-[12px] font-mono-tech whitespace-pre-wrap break-words overflow-x-auto leading-relaxed"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              >
                {selectedTailored.tailored_markdown}
              </pre>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

