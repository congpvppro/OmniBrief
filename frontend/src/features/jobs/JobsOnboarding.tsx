import { Sparkles } from "lucide-react";
import { useState } from "react";
import type {
  JobsOnboardingPayload,
  OnboardingRolePreset,
  RoleCategory,
  StarterAtsPreset,
  WorkMode,
} from "./types";

interface JobsOnboardingProps {
  rolePresets: OnboardingRolePreset[];
  atsPresets: StarterAtsPreset[];
  isSubmitting: boolean;
  onSubmit: (payload: JobsOnboardingPayload) => Promise<boolean>;
}

const CITY_OPTIONS = ["Ho Chi Minh City", "Hanoi", "Da Nang", "Global Remote"] as const;
const WORK_MODE_OPTIONS: ReadonlyArray<{ id: WorkMode; label: string }> = [
  { id: "remote", label: "Remote" },
  { id: "hybrid", label: "Hybrid" },
  { id: "onsite", label: "On-site" },
];

export function JobsOnboarding({
  rolePresets,
  atsPresets,
  isSubmitting,
  onSubmit,
}: JobsOnboardingProps) {
  const [selectedRoles, setSelectedRoles] = useState<RoleCategory[]>([]);
  const [selectedModes, setSelectedModes] = useState<WorkMode[]>(["remote", "hybrid"]);
  const [selectedCities, setSelectedCities] = useState<string[]>([]);
  const [includeStarterAts, setIncludeStarterAts] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);

  function toggleRole(roleId: RoleCategory): void {
    setValidationError(null);
    setSelectedRoles((prev) => {
      if (prev.includes(roleId)) {
        return prev.filter((item) => item !== roleId);
      }
      if (prev.length >= 3) {
        setValidationError("Select up to 3 target roles.");
        return prev;
      }
      return [...prev, roleId];
    });
  }

  function toggleMode(mode: WorkMode): void {
    setSelectedModes((prev) =>
      prev.includes(mode) ? prev.filter((item) => item !== mode) : [...prev, mode],
    );
  }

  function toggleCity(city: string): void {
    setSelectedCities((prev) =>
      prev.includes(city) ? prev.filter((item) => item !== city) : [...prev, city],
    );
  }

  async function handleStart(): Promise<void> {
    if (selectedRoles.length === 0) {
      setValidationError("Pick 1 to 3 target roles to start scouting.");
      return;
    }
    setValidationError(null);
    await onSubmit({
      roles: selectedRoles,
      work_modes: selectedModes.length > 0 ? selectedModes : ["remote", "hybrid"],
      cities: selectedCities,
      include_starter_ats: includeStarterAts,
      background: false,
    });
  }

  return (
    <div className="flex-1 flex items-center justify-center p-6 overflow-y-auto">
      <div
        className="max-w-3xl w-full p-7 rounded-xl border space-y-6"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="space-y-2">
          <p
            className="font-mono-tech text-[12px] uppercase tracking-wider m-0"
            style={{ color: "var(--accent)" }}
          >
            1-Click Setup · Global, ATS & Vietnam Boards
          </p>
          <h2 className="font-editorial text-[25px] font-medium leading-snug m-0">
            Set up your Job Scout
          </h2>
          <p className="text-[14px] leading-relaxed m-0" style={{ color: "var(--ink-secondary)" }}>
            Pick 1–3 target roles and preferred locations. OmniBrief creates your starter Job
            Watch and runs the first scan with bilingual EN/VI labeling and VND/USD salary parsing.
          </p>
        </div>

        {/* Target Roles (1-3) */}
        <div className="space-y-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[13px] font-medium" style={{ color: "var(--ink-primary)" }}>
              Target roles (select 1–3)
            </span>
            <span className="font-mono-tech text-[12px]" style={{ color: "var(--ink-muted)" }}>
              {selectedRoles.length}/3 selected
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {rolePresets.map((preset) => {
              const active = selectedRoles.includes(preset.id);
              return (
                <button
                  key={preset.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => toggleRole(preset.id)}
                  className="px-3 py-1.5 rounded-md border text-[13px] font-medium cursor-pointer transition-colors"
                  style={
                    active
                      ? {
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent)",
                          color: "var(--accent)",
                        }
                      : {
                          backgroundColor: "var(--bg-canvas)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--ink-secondary)",
                        }
                  }
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
        </div>

        {/* Work Modes & Cities */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          <div className="space-y-2.5">
            <span
              className="block text-[13px] font-medium"
              style={{ color: "var(--ink-primary)" }}
            >
              Preferred work mode
            </span>
            <div className="flex flex-wrap gap-2">
              {WORK_MODE_OPTIONS.map((mode) => {
                const active = selectedModes.includes(mode.id);
                return (
                  <button
                    key={mode.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleMode(mode.id)}
                    className="px-3 py-1.5 rounded-md border text-[13px] cursor-pointer transition-colors"
                    style={
                      active
                        ? {
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--accent)",
                            color: "var(--accent)",
                          }
                        : {
                            backgroundColor: "var(--bg-canvas)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-secondary)",
                          }
                    }
                  >
                    {mode.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="space-y-2.5">
            <span
              className="block text-[13px] font-medium"
              style={{ color: "var(--ink-primary)" }}
            >
              Cities & region
            </span>
            <div className="flex flex-wrap gap-2">
              {CITY_OPTIONS.map((city) => {
                const active = selectedCities.includes(city);
                return (
                  <button
                    key={city}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleCity(city)}
                    className="px-3 py-1.5 rounded-md border text-[13px] cursor-pointer transition-colors"
                    style={
                      active
                        ? {
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--accent)",
                            color: "var(--accent)",
                          }
                        : {
                            backgroundColor: "var(--bg-canvas)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--ink-secondary)",
                          }
                    }
                  >
                    {city}
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        {/* Starter AI/Tech Company ATS Toggle */}
        <label
          className="flex items-start gap-3 p-4 rounded-lg border cursor-pointer"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <input
            type="checkbox"
            checked={includeStarterAts}
            onChange={(event) => setIncludeStarterAts(event.target.checked)}
            className="mt-1 accent-[var(--accent)]"
          />
          <div className="space-y-1">
            <span className="block text-[14px] font-medium" style={{ color: "var(--ink-primary)" }}>
              Include curated AI/Tech company ATS boards
            </span>
            <span className="block text-[13px]" style={{ color: "var(--ink-muted)" }}>
              Saves {atsPresets.length} direct career boards (
              {atsPresets
                .slice(0, 4)
                .map((p) => p.company)
                .join(", ")}
              …) to your Job Watch for direct ATS tracking.
            </span>
          </div>
        </label>

        {validationError && (
          <p role="alert" className="text-[13px] m-0" style={{ color: "var(--danger)" }}>
            {validationError}
          </p>
        )}

        <div className="flex items-center justify-end gap-3 pt-1">
          <button
            type="button"
            disabled={isSubmitting}
            onClick={() => void handleStart()}
            className="ob-btn ob-btn-primary"
          >
            <Sparkles size={15} aria-hidden="true" />
            <span>{isSubmitting ? "Creating watch & scanning..." : "Start scouting"}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
