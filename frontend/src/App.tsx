import { LoginView } from "./features/auth/LoginView";
import { useAuth } from "./features/auth/useAuth";
import { WorkspaceShell } from "./features/workspace/WorkspaceShell";
import { useTheme } from "./shared/theme/useTheme";

export default function App() {
  const { theme, toggleTheme } = useTheme();
  const { status, actor, errorMessage, isSubmitting, submitLogin, signOut } = useAuth();

  if (status === "loading") {
    return (
      <div
        className="min-h-screen flex items-center justify-center p-6"
        style={{ backgroundColor: "var(--bg-canvas)", color: "var(--ink-muted)" }}
      >
        <p className="font-mono-tech text-[13px]" role="status">
          Verifying workspace session...
        </p>
      </div>
    );
  }

  if (status !== "authenticated" || actor === null) {
    return (
      <LoginView
        theme={theme}
        onToggleTheme={toggleTheme}
        errorMessage={errorMessage}
        isSubmitting={isSubmitting}
        onSubmit={submitLogin}
      />
    );
  }

  return (
    <WorkspaceShell
      actor={actor}
      theme={theme}
      onToggleTheme={toggleTheme}
      onSignOut={signOut}
      isSigningOut={isSubmitting}
      errorMessage={errorMessage}
    />
  );
}
