export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export interface RetrievedChunk {
  id: number;
  filename: string;
  source_type: string;
  allowed_groups: string[];
  rerank_score?: number;
  text: string;
}

export interface QueryResponse {
  answer: string;
  citations: string[];
  retrieved_chunks: RetrievedChunk[];
  cached: boolean;
}

export interface AuditLogItem {
  id: number;
  username: string | null;
  query: string;
  response: string;
  timestamp: string;
  retrieved_chunks: unknown;
}

export interface DLQRecord {
  id: number;
  filepath: string;
  source_type: string;
  error_message: string;
  retry_count: number;
  status: string;
  created_at: string;
}

export interface SessionUser {
  username: string;
  groups: string[];
}

/** An error answer of the API, with its HTTP status. */
export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const CSRF_HEADER = { "X-Requested-With": "XMLHttpRequest" };

/** The message of a thrown value, or `fallback` when it has none. */
export function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

export function getStoredUser(): SessionUser | null {
  if (typeof window === "undefined") return null;
  const user = localStorage.getItem("atc_user");
  return user ? JSON.parse(user) : null;
}

export function setStoredSession(username: string, groups: string[]) {
  if (typeof window === "undefined") return;
  localStorage.removeItem("atc_token");
  localStorage.setItem("atc_user", JSON.stringify({ username, groups }));
}

export function clearStoredSession() {
  if (typeof window === "undefined") return;
  localStorage.removeItem("atc_token");
  localStorage.removeItem("atc_user");
}

export async function loginUser(username: string, password: string) {
  const formData = new URLSearchParams();
  formData.append("username", username);
  formData.append("password", password);

  const res = await fetch(`${API_URL}/auth/token`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      ...CSRF_HEADER,
    },
    body: formData.toString(),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Login failed" }));
    throw new Error(err.detail || "Invalid credentials");
  }

  return res.json();
}

export async function logoutUser() {
  await fetch(`${API_URL}/auth/logout`, {
    method: "POST",
    credentials: "include",
    headers: { ...CSRF_HEADER },
  }).catch(() => null);
  clearStoredSession();
}

export async function fetchCurrentUser(): Promise<SessionUser | null> {
  const res = await fetch(`${API_URL}/auth/me`, {
    credentials: "include",
  });
  if (!res.ok) {
    clearStoredSession();
    return null;
  }
  const user: SessionUser = await res.json();
  setStoredSession(user.username, user.groups);
  return user;
}

export async function queryRAG(query: string): Promise<QueryResponse> {
  const res = await fetch(`${API_URL}/query`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...CSRF_HEADER,
    },
    body: JSON.stringify({ query }),
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Query failed" }));
    throw new Error(err.detail || "Query request failed");
  }

  return res.json();
}

export async function triggerSeedIngest() {
  const res = await fetch(`${API_URL}/ingest`, {
    method: "POST",
    credentials: "include",
    headers: { ...CSRF_HEADER },
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Ingest failed" }));
    throw new Error(err.detail || "Seed ingestion dispatch failed");
  }

  return res.json();
}

export async function uploadAndIngest(file: File, allowedGroups: string[], replace = false) {
  if (!allowedGroups || allowedGroups.length === 0) {
    throw new Error("At least one ACL group must be selected.");
  }
  const formData = new FormData();
  formData.append("file", file);
  formData.append("allowed_groups", allowedGroups.join(","));
  formData.append("replace", String(replace));

  const res = await fetch(`${API_URL}/ingest/file`, {
    method: "POST",
    credentials: "include",
    headers: { ...CSRF_HEADER },
    body: formData,
  });

  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: "Upload failed" }));
    throw new ApiError(err.detail || "File upload failed", res.status);
  }

  return res.json();
}

export async function fetchAuditLogs(limit = 50): Promise<{ logs: AuditLogItem[]; total: number }> {
  const res = await fetch(`${API_URL}/admin/logs?limit=${limit}`, {
    credentials: "include",
  });

  if (!res.ok) throw new Error("Failed to fetch audit logs");
  return res.json();
}

export async function fetchDLQRecords(): Promise<{ records: DLQRecord[]; total: number }> {
  const res = await fetch(`${API_URL}/admin/dlq`, {
    credentials: "include",
  });

  if (!res.ok) throw new Error("Failed to fetch DLQ records");
  return res.json();
}

export async function retryDLQTask(id: number) {
  const res = await fetch(`${API_URL}/admin/dlq/${id}/retry`, {
    method: "POST",
    credentials: "include",
    headers: { ...CSRF_HEADER },
  });

  if (!res.ok) throw new Error("Failed to retry DLQ task");
  return res.json();
}
