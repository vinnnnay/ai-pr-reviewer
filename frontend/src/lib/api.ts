export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8000";

export interface MonitoredRepo {
  id: number;
  owner: string;
  name: string;
  repo_url: string;
  default_branch: string;
  ownership_mode: "owned_writable" | "external_suggest_only" | string;
  can_apply_changes: boolean;
  etag: string | null;
  last_synced_at: string | null;
  created_at: string;
  open_pr_count: number;
}

export interface PullRequestSummary {
  id: number;
  repo_id: number;
  pr_number: number;
  title: string;
  author: string;
  state: string;
  head_sha: string;
  head_ref: string;
  html_url: string;
  review_status: "pending" | "reviewing" | "completed" | "failed" | string;
  risk_level: "low" | "medium" | "high" | null;
  summary: string | null;
  updated_at: string;
  finding_count: number;
}

export interface DiffLine {
  line_number: number | null;
  old_line_number: number | null;
  kind: "context" | "add" | "remove" | "hunk";
  content: string;
}

export interface ParsedFilePatch {
  filename: string;
  status: string;
  additions: number;
  deletions: number;
  patch: string;
  valid_lines: number[];
  lines: DiffLine[];
}

export interface ReviewFinding {
  id: number;
  pr_id: number;
  file_path: string;
  line_number: number;
  severity: "critical" | "warning" | "suggestion" | string;
  category: "bug" | "security" | "tests" | "quality" | string;
  title: string;
  explanation: string;
  original_code: string | null;
  suggested_code: string | null;
  confidence: number;
  source_agent: "bug" | "security" | "tests" | "static" | string;
  user_edited_body: string | null;
  posted_to_github: boolean;
  created_at: string;
}

export interface PullRequestDetail extends PullRequestSummary {
  repo_owner: string;
  repo_name: string;
  repo_url: string;
  ownership_mode: "owned_writable" | "external_suggest_only" | string;
  can_apply_changes: boolean;
  files: ParsedFilePatch[];
  findings: ReviewFinding[];
}

export interface SyncResponse {
  repo_id: number;
  not_modified: boolean;
  synced_prs: number;
  queued_reviews: number;
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });

  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      if (data?.detail) {
        message = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
    } catch {
      // keep default message
    }
    throw new Error(message);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return res.json() as Promise<T>;
}

export const api = {
  listRepos: () => apiFetch<MonitoredRepo[]>("/api/repos"),
  addRepo: (repo_url: string) =>
    apiFetch<MonitoredRepo>("/api/repos", {
      method: "POST",
      body: JSON.stringify({ repo_url }),
    }),
  deleteRepo: (repoId: number) =>
    apiFetch<void>(`/api/repos/${repoId}`, { method: "DELETE" }),
  syncRepo: (repoId: number) =>
    apiFetch<SyncResponse>(`/api/repos/${repoId}/sync`, { method: "POST" }),
  listRepoPRs: (repoId: number) =>
    apiFetch<PullRequestSummary[]>(`/api/repos/${repoId}/prs`),
  getPRDetail: (prId: number) => apiFetch<PullRequestDetail>(`/api/prs/${prId}`),
  triggerPRReview: (prId: number) =>
    apiFetch<PullRequestSummary>(`/api/prs/${prId}/review`, { method: "POST" }),
  updateFinding: (
    findingId: number,
    payload: {
      explanation?: string;
      suggested_code?: string;
      user_edited_body?: string;
    }
  ) =>
    apiFetch<ReviewFinding>(`/api/findings/${findingId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  postFindingToGitHub: (findingId: number) =>
    apiFetch<{ finding_id: number; posted_to_github: boolean; comment_url: string | null; mode: string }>(
      `/api/findings/${findingId}/post`,
      { method: "POST" }
    ),
  applyFindingToBranch: (findingId: number) =>
    apiFetch<{ finding_id: number; applied: boolean; commit_sha: string | null; commit_url: string | null }>(
      `/api/findings/${findingId}/apply`,
      { method: "POST" }
    ),
};
