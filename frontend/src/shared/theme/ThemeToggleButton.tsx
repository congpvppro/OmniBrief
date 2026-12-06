import { Moon, Sun } from "lucide-react";
import type { ThemeMode } from "./useTheme";

interface ThemeToggleButtonProps {
  theme: ThemeMode;
  onToggle: () => void;
  className?: string;
}

export function ThemeToggleButton({
  theme,
  onToggle,
  className = "",
}: ThemeToggleButtonProps) {
  const nextThemeLabel = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-label={nextThemeLabel}
      className={`ob-btn ob-btn-secondary min-h-[38px] px-3 text-[13px] ${className}`.trim()}
    >
      {theme === "dark" ? <Sun size={15} aria-hidden="true" /> : <Moon size={15} aria-hidden="true" />}
      <span>{theme === "dark" ? "Light" : "Dark"}</span>
    </button>
  );
}
