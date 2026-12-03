export type AuthMode = "cookie" | "dev_auto_login";

export interface OwnerSession {
  user_id: string;
  email: string;
  auth_mode: AuthMode;
}

export interface LoginCredentials {
  email: string;
  password: string;
}

export interface ProblemDetails {
  type: string;
  title: string;
  status: number;
  detail: string;
  code: string;
  trace_id: string;
}
