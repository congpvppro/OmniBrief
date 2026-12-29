import type { ProblemDetails } from "./types";

export class ApiProblemError extends Error {
  readonly problem: ProblemDetails;

  constructor(problem: ProblemDetails) {
    super(problem.detail);
    this.name = "ApiProblemError";
    this.problem = problem;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseProblemDetails(raw: unknown, fallbackStatus: number): ProblemDetails {
  if (
    isRecord(raw) &&
    typeof raw.detail === "string" &&
    typeof raw.code === "string" &&
    typeof raw.status === "number"
  ) {
    return {
      type: typeof raw.type === "string" ? raw.type : "about:blank",
      title: typeof raw.title === "string" ? raw.title : "Request error",
      status: raw.status,
      detail: raw.detail,
      code: raw.code,
      trace_id: typeof raw.trace_id === "string" ? raw.trace_id : "",
    };
  }

  return {
    type: "about:blank",
    title: "Request error",
    status: fallbackStatus,
    detail: `Request failed with status ${fallbackStatus}.`,
    code: `HTTP_${fallbackStatus}`,
    trace_id: "",
  };
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit,
  validate: (payload: unknown) => T,
): Promise<T> {
  const isFormData = typeof FormData !== "undefined" && init.body instanceof FormData;
  const response = await fetch(path, {
    ...init,
    credentials: "include",
    headers: {
      Accept: "application/json",
      ...(init.body && !isFormData ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });

  const text = await response.text();
  let parsed: unknown = null;
  if (text.length > 0) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    throw new ApiProblemError(parseProblemDetails(parsed, response.status));
  }

  return validate(parsed);
}
