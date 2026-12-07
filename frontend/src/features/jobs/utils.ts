import type {
  JobPosting,
  RoleCategory,
  SalaryInterval,
  SeniorityLevel,
  WorkMode,
} from "./types";

export const ROLE_CATEGORY_LABELS: Record<RoleCategory, string> = {
  ai_ml: "AI / ML",
  backend: "Backend",
  fullstack: "Fullstack",
  frontend: "Frontend",
  data: "Data",
  devops_cloud: "DevOps / Cloud",
  mobile: "Mobile",
  security: "Security",
  product_design: "Product & Design",
  other: "Engineering",
};

export const WORK_MODE_LABELS: Record<WorkMode, string> = {
  remote: "Remote",
  hybrid: "Hybrid",
  onsite: "On-site",
  unknown: "Unspecified",
};

export const SENIORITY_LABELS: Record<SeniorityLevel, string> = {
  intern: "Intern",
  junior: "Junior",
  mid: "Mid-level",
  senior: "Senior",
  staff_lead: "Staff / Lead",
  unknown: "",
};

export const BOARD_LABELS: Record<string, string> = {
  linkedin: "LinkedIn",
  indeed: "Indeed",
  ats: "Company ATS",
  topdev: "TopDev",
  vietnamworks: "VietnamWorks",
  itviec: "ITViec",
};

const INTERVAL_SUFFIX: Record<SalaryInterval, string> = {
  yearly: "/yr",
  monthly: "/mo",
  weekly: "/wk",
  hourly: "/hr",
};

function formatCompactAmount(amount: number, currency: string): string {
  if (currency === "VND") {
    const millions = amount / 1_000_000;
    if (millions >= 1) {
      const formatted = Number.isInteger(millions) ? String(millions) : millions.toFixed(1);
      return `${formatted}M`;
    }
    return amount.toLocaleString("en-US");
  }
  if (currency === "USD" && amount >= 10_000 && amount % 1000 === 0) {
    return `$${Math.round(amount / 1000)}k`;
  }
  if (currency === "USD") {
    return `$${amount.toLocaleString("en-US")}`;
  }
  return `${amount.toLocaleString("en-US")} ${currency}`;
}

export function formatSalary(posting: JobPosting): string {
  const { salary_min, salary_max, salary_currency, salary_interval, salary_raw } = posting;
  if (salary_min === null && salary_max === null) {
    return salary_raw && salary_raw.trim() ? salary_raw : "Salary undisclosed";
  }
  const currency = (salary_currency || "USD").toUpperCase();
  const suffix = salary_interval ? INTERVAL_SUFFIX[salary_interval] : "";

  if (salary_min !== null && salary_max !== null) {
    const minText = formatCompactAmount(salary_min, currency);
    const maxText = formatCompactAmount(salary_max, currency);
    const unit = currency === "VND" ? " VND" : "";
    return `${minText}–${maxText}${unit}${suffix}`;
  }
  if (salary_max !== null) {
    const maxText = formatCompactAmount(salary_max, currency);
    const unit = currency === "VND" ? " VND" : "";
    return `Up to ${maxText}${unit}${suffix}`;
  }
  const minText = formatCompactAmount(salary_min ?? 0, currency);
  const unit = currency === "VND" ? " VND" : "";
  return `From ${minText}${unit}${suffix}`;
}

export function formatPostedAge(isoTimestamp: string | null): string {
  if (!isoTimestamp) {
    return "Recently";
  }
  const parsedMs = Date.parse(isoTimestamp);
  if (Number.isNaN(parsedMs)) {
    return "Recently";
  }
  const diffHours = Math.max(0, Math.floor((Date.now() - parsedMs) / 3_600_000));
  if (diffHours < 1) {
    return "Just now";
  }
  if (diffHours < 24) {
    return `${diffHours}h ago`;
  }
  const diffDays = Math.floor(diffHours / 24);
  return `${diffDays}d ago`;
}

export function formatBoardName(board: string): string {
  return BOARD_LABELS[board] ?? board;
}

export function safeExternalUrl(rawUrl: string): string | null {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}

export function formatDateLabel(isoTimestamp: string | null): string | null {
  if (!isoTimestamp) {
    return null;
  }
  const parsed = new Date(isoTimestamp);
  if (Number.isNaN(parsed.getTime())) {
    return null;
  }
  return parsed.toISOString().slice(0, 10);
}
