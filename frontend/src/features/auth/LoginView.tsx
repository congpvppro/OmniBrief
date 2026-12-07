import { type FormEvent, useState } from "react";
import type { LoginCredentials } from "../../shared/api/types";
import { ThemeToggleButton } from "../../shared/theme/ThemeToggleButton";
import type { ThemeMode } from "../../shared/theme/useTheme";

interface LoginViewProps {
  theme: ThemeMode;
  onToggleTheme: () => void;
  errorMessage: string | null;
  isSubmitting: boolean;
  onSubmit: (credentials: LoginCredentials) => Promise<void>;
}

export function LoginView({
  theme,
  onToggleTheme,
  errorMessage,
  isSubmitting,
  onSubmit,
}: LoginViewProps) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await onSubmit({ email, password });
  }

  return (
    <div
      className="min-h-screen flex flex-col justify-between px-6 py-6"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--ink-primary)" }}
    >
      <header className="flex items-center justify-between max-w-5xl w-full mx-auto">
        <div className="flex items-center gap-2.5">
          <span
            aria-hidden="true"
            className="inline-block w-2.5 h-2.5 rounded-xs"
            style={{ backgroundColor: "var(--accent)" }}
          />
          <span className="font-editorial text-[18px] font-medium tracking-tight">OmniBrief</span>
        </div>

        <ThemeToggleButton theme={theme} onToggle={onToggleTheme} />
      </header>

      <main className="w-full max-w-sm mx-auto my-12">
        <section
          aria-labelledby="owner-login-heading"
          className="p-7 rounded-xl border"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <p className="font-mono-tech text-[12px] font-medium mb-2" style={{ color: "var(--accent)" }}>
            Self-hosted workspace
          </p>
          <h1 id="owner-login-heading" className="font-editorial text-[28px] font-medium tracking-tight m-0">
            Owner Sign In
          </h1>
          <p className="text-[14px] leading-relaxed mt-2 mb-6" style={{ color: "var(--ink-muted)" }}>
            Authenticate with your configured owner credentials to open your personal intelligence
            workspace.
          </p>

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label
                htmlFor="owner-email"
                className="block text-[13px] font-medium mb-1.5"
                style={{ color: "var(--ink-secondary)" }}
              >
                Owner Email
              </label>
              <input
                id="owner-email"
                name="email"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="owner@omnibrief.local"
                className="w-full h-11 px-3 rounded-md border text-[15px]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              />
            </div>

            <div>
              <label
                htmlFor="owner-password"
                className="block text-[13px] font-medium mb-1.5"
                style={{ color: "var(--ink-secondary)" }}
              >
                Password
              </label>
              <input
                id="owner-password"
                name="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className="w-full h-11 px-3 rounded-md border text-[15px]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--ink-primary)",
                }}
              />
            </div>

            {errorMessage && (
              <div
                role="alert"
                className="p-3 rounded-md border text-[13px] leading-snug"
                style={{
                  backgroundColor: "var(--danger-soft)",
                  borderColor: "var(--danger)",
                  color: "var(--danger)",
                }}
              >
                {errorMessage}
              </div>
            )}

            <button
              type="submit"
              disabled={isSubmitting}
              className="ob-btn ob-btn-primary w-full mt-2"
            >
              {isSubmitting ? "Signing in..." : "Sign in"}
            </button>
          </form>
        </section>
      </main>

      <footer className="max-w-5xl w-full mx-auto text-[13px]" style={{ color: "var(--ink-muted)" }}>
        <span className="font-mono-tech">v0.1.0 · Single-Owner Mode</span>
      </footer>
    </div>
  );
}
