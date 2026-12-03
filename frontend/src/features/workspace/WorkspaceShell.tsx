import { Briefcase, LogOut, Mail, MessageSquare, Newspaper } from "lucide-react";
import type { OwnerSession } from "../../shared/api/types";
import { ThemeToggleButton } from "../../shared/theme/ThemeToggleButton";
import type { ThemeMode } from "../../shared/theme/useTheme";

interface WorkspaceShellProps {
  actor: OwnerSession;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onSignOut: () => Promise<void>;
  isSigningOut: boolean;
  errorMessage?: string | null;
}

const UPCOMING_PHASES = [
  { label: "Emails", phase: "Phase 2", Icon: Mail },
  { label: "Jobs", phase: "Phase 3", Icon: Briefcase },
  { label: "Assistant", phase: "Phase 4", Icon: MessageSquare },
] as const;

export function WorkspaceShell({
  actor,
  theme,
  onToggleTheme,
  onSignOut,
  isSigningOut,
  errorMessage = null,
}: WorkspaceShellProps) {
  const todayIso = new Date().toISOString().slice(0, 10);

  return (
    <div
      className="min-h-screen flex flex-col lg:grid lg:grid-cols-[248px_minmax(0,1fr)_minmax(340px,42%)]"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--ink-primary)" }}
    >
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>

      {/* Left Navigation Rail */}
      <aside
        aria-label="Workspace navigation"
        className="flex flex-col justify-between border-b lg:border-b-0 lg:border-r p-4"
        style={{
          backgroundColor: "var(--bg-rail)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="space-y-6">
          <div className="flex items-center justify-between px-1.5 pt-1">
            <div className="flex items-center gap-2.5">
              <span
                aria-hidden="true"
                className="inline-block w-2.5 h-2.5 rounded-xs"
                style={{ backgroundColor: "var(--accent)" }}
              />
              <span className="text-[15px] font-semibold tracking-tight">OmniBrief</span>
            </div>
            <span
              className="font-mono-tech text-[13px] px-2 py-0.5 rounded border"
              style={{
                borderColor: "var(--border-hairline)",
                color: "var(--ink-muted)",
              }}
            >
              Phase 1
            </span>
          </div>

          <nav aria-label="Primary modules" className="space-y-5">
            <div>
              <p
                className="text-[13px] font-medium px-2.5 mb-2"
                style={{ color: "var(--ink-muted)" }}
              >
                Intelligence
              </p>
              <button
                type="button"
                aria-current="page"
                className="w-full flex items-center justify-between px-2.5 py-2.5 rounded-md border text-[14px] font-medium text-left"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              >
                <span className="flex items-center gap-2.5">
                  <Newspaper size={16} aria-hidden="true" style={{ color: "var(--accent)" }} />
                  <span>Daily Brief</span>
                </span>
              </button>
            </div>

            <div>
              <p
                className="text-[13px] font-medium px-2.5 mb-2"
                style={{ color: "var(--ink-muted)" }}
              >
                Upcoming
              </p>
              <ul className="space-y-1 list-none p-0 m-0">
                {UPCOMING_PHASES.map(({ label, phase, Icon }) => (
                  <li key={label}>
                    <button
                      type="button"
                      disabled
                      aria-disabled="true"
                      className="w-full flex items-center justify-between px-2.5 py-2 rounded-md text-[14px] text-left opacity-50 cursor-not-allowed"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      <span className="flex items-center gap-2.5">
                        <Icon size={15} aria-hidden="true" />
                        <span>{label}</span>
                      </span>
                      <span className="font-mono-tech text-[13px]">{phase}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </nav>
        </div>

        <div
          className="pt-4 mt-6 border-t space-y-3"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="px-1.5">
            <p className="text-[13px] font-medium truncate" title={actor.email}>
              {actor.email}
            </p>
            <p className="font-mono-tech text-[13px] mt-0.5" style={{ color: "var(--ink-muted)" }}>
              Session: {actor.auth_mode}
            </p>
          </div>

          {errorMessage && (
            <div
              role="alert"
              className="p-2.5 rounded-md border text-[13px] leading-snug"
              style={{
                backgroundColor: "var(--danger-soft)",
                borderColor: "var(--danger)",
                color: "var(--danger)",
              }}
            >
              {errorMessage}
            </div>
          )}

          <div className="flex items-center gap-2">
            <ThemeToggleButton theme={theme} onToggle={onToggleTheme} className="flex-1 px-2.5" />

            <button
              type="button"
              onClick={() => void onSignOut()}
              disabled={isSigningOut}
              aria-label="Sign out"
              className="ob-btn ob-btn-secondary min-h-[38px] px-3 text-[13px]"
            >
              <LogOut size={15} aria-hidden="true" />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </aside>

      {/* Center Daily Brief Column */}
      <main id="main-content" className="flex flex-col min-w-0">
        <header
          className="flex items-center justify-between px-6 py-4 border-b"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div>
            <h1 className="text-[20px] font-semibold tracking-tight m-0">Daily Brief</h1>
            <p className="font-mono-tech text-[13px] mt-1" style={{ color: "var(--ink-muted)" }}>
              {todayIso} · Ranked AI intelligence
            </p>
          </div>
          <span
            className="font-mono-tech text-[13px] px-2.5 py-1 rounded-md border"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              color: "var(--ink-muted)",
            }}
          >
            0 articles
          </span>
        </header>

        <section
          aria-label="Daily Brief articles"
          className="flex-1 flex items-center justify-center p-6"
        >
          <div
            className="max-w-md w-full p-6 rounded-lg border"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <p className="font-mono-tech text-[13px] font-medium mb-2" style={{ color: "var(--accent)" }}>
              Ready for ingestion
            </p>
            <h2 className="text-[17px] font-semibold m-0">No curated articles yet</h2>
            <p
              className="text-[14px] leading-relaxed mt-2 mb-0"
              style={{ color: "var(--ink-muted)" }}
            >
              Your workspace and database baseline are ready. Curated AI lab blogs, Hugging Face
              papers, Hacker News threads, and GitHub Trending releases will appear here once source
              sync is enabled.
            </p>
          </div>
        </section>
      </main>

      {/* Right Focused Article Reader Pane */}
      <aside
        aria-label="Article Reader"
        className="hidden lg:flex flex-col border-l p-6"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="pb-4 border-b" style={{ borderColor: "var(--border-hairline)" }}>
          <p className="font-mono-tech text-[13px] font-medium m-0" style={{ color: "var(--ink-muted)" }}>
            Article Reader
          </p>
        </div>

        <div className="flex-1 flex items-center justify-center">
          <div className="max-w-[42ch] space-y-2">
            <h2 className="text-[16px] font-medium m-0">Nothing selected</h2>
            <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-muted)" }}>
              Select an article from your Daily Brief to inspect Signal Heat provenance,
              Vietnamese takeaways, and sanitized full text on demand.
            </p>
          </div>
        </div>
      </aside>
    </div>
  );
}
