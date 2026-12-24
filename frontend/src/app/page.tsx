"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  ExternalLink,
  GitPullRequest,
  Plus,
  RefreshCw,
  Shield,
  Sparkles,
  Trash2,
} from "lucide-react";
import { api, MonitoredRepo, PullRequestSummary } from "@/lib/api";
import { OwnershipBadge, ReviewStatusBadge, RiskBadge } from "@/components/Badges";

export default function DashboardHomePage() {
  const [repos, setRepos] = useState<MonitoredRepo[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState<number | null>(null);
  const [prs, setPrs] = useState<PullRequestSummary[]>([]);
  const [repoUrl, setRepoUrl] = useState("");
  const [loadingRepos, setLoadingRepos] = useState(true);
  const [loadingPrs, setLoadingPrs] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [syncingId, setSyncingId] = useState<number | null>(null);
  const [reviewingPrId, setReviewingPrId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  const loadRepos = useCallback(async () => {
    try {
      const data = await api.listRepos();
      setRepos(data);
      setSelectedRepoId((prev) => {
        if (prev && data.some((r) => r.id === prev)) return prev;
        return data[0]?.id ?? null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load repositories");
    } finally {
      setLoadingRepos(false);
    }
  }, []);

  const loadPrs = useCallback(async (repoId: number) => {
    setLoadingPrs(true);
    try {
      const data = await api.listRepoPRs(repoId);
      setPrs(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load pull requests");
    } finally {
      setLoadingPrs(false);
    }
  }, []);

  useEffect(() => {
    loadRepos();
  }, [loadRepos]);

  useEffect(() => {
    if (selectedRepoId !== null) {
      loadPrs(selectedRepoId);
    } else {
      setPrs([]);
    }
  }, [selectedRepoId, loadPrs]);

  // Poll automatically while any PR is pending or reviewing
  useEffect(() => {
    if (selectedRepoId === null) return;
    const hasActive = prs.some(
      (p) => p.review_status === "pending" || p.review_status === "reviewing"
    );
    if (!hasActive) return;

    const timer = setInterval(() => {
      loadPrs(selectedRepoId);
    }, 4000);
    return () => clearInterval(timer);
  }, [prs, selectedRepoId, loadPrs]);

  async function handleAddRepo(e: React.FormEvent) {
    e.preventDefault();
    if (!repoUrl.trim()) return;
    setSubmitting(true);
    setError(null);
    setBanner(null);

    try {
      const created = await api.addRepo(repoUrl.trim());
      setRepoUrl("");
      setBanner(
        `Monitoring ${created.owner}/${created.name} (${
          created.ownership_mode === "owned_writable" ? "Owner Mode" : "Suggest Only"
        }).`
      );
      await loadRepos();
      setSelectedRepoId(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add repository");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSync(repoId: number) {
    setSyncingId(repoId);
    setError(null);
    setBanner(null);
    try {
      const res = await api.syncRepo(repoId);
      setBanner(
        res.not_modified
          ? "ETag 304 Not Modified — no new PR changes on GitHub."
          : `Synced ${res.synced_prs} open PR(s); queued ${res.queued_reviews} AI review(s).`
      );
      await loadRepos();
      if (selectedRepoId === repoId) {
        await loadPrs(repoId);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sync failed");
    } finally {
      setSyncingId(null);
    }
  }

  async function handleDeleteRepo(repoId: number) {
    setError(null);
    try {
      await api.deleteRepo(repoId);
      await loadRepos();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove repository");
    }
  }

  async function handleTriggerReview(prId: number) {
    setReviewingPrId(prId);
    setError(null);
    try {
      await api.triggerPRReview(prId);
      if (selectedRepoId !== null) {
        await loadPrs(selectedRepoId);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to queue AI review");
    } finally {
      setReviewingPrId(null);
    }
  }

  const selectedRepo = repos.find((r) => r.id === selectedRepoId) ?? null;

  return (
    <div className="min-h-screen">
      {/* Top Navbar */}
      <header className="border-b border-slate-800/80 bg-[#0b1120]/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/20 text-indigo-400 ring-1 ring-indigo-500/40">
              <Shield className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base font-semibold tracking-tight text-white">
                AI PR Monitor & Code Review
              </h1>
              <p className="text-xs text-slate-400">
                LangGraph + Gemini Multi-Agent Security & Logic Review
              </p>
            </div>
          </div>
          <span className="hidden rounded-full border border-slate-800 bg-slate-900 px-3 py-1 text-xs text-slate-400 sm:inline-block">
            ETag Smart Poller · Ruff + Bandit + Gemini 2.5 Flash
          </span>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-8 px-6 py-8">
        {/* Add Repo Bar */}
        <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-6 shadow-xl">
          <div className="mb-3 flex flex-col justify-between gap-2 sm:flex-row sm:items-center">
            <div>
              <h2 className="text-lg font-semibold text-white">Monitor a GitHub Repository</h2>
              <p className="text-sm text-slate-400">
                Paste any public GitHub URL (e.g.{" "}
                <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-indigo-300">
                  https://github.com/fastapi/fastapi
                </code>
                ). Ownership permissions are detected automatically.
              </p>
            </div>
          </div>

          <form onSubmit={handleAddRepo} className="mt-4 flex flex-col gap-3 sm:flex-row">
            <input
              type="text"
              value={repoUrl}
              onChange={(e) => setRepoUrl(e.target.value)}
              placeholder="https://github.com/owner/repo"
              className="flex-1 rounded-xl border border-slate-700 bg-slate-950/90 px-4 py-3 text-sm text-slate-100 placeholder-slate-500 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/20"
            />
            <button
              type="submit"
              disabled={submitting || !repoUrl.trim()}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-indigo-600 px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-indigo-600/20 transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Plus className="h-4 w-4" />
              {submitting ? "Adding & Syncing..." : "Monitor Repository"}
            </button>
          </form>

          {error ? (
            <div className="mt-4 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-300">
              {error}
            </div>
          ) : null}
          {banner ? (
            <div className="mt-4 rounded-xl border border-indigo-500/30 bg-indigo-500/10 px-4 py-3 text-sm text-indigo-200">
              {banner}
            </div>
          ) : null}
        </section>

        {/* Monitored Repositories Grid */}
        <section className="space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              Monitored Repositories ({repos.length})
            </h2>
          </div>

          {loadingRepos ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-8 text-center text-sm text-slate-400">
              Loading monitored repositories...
            </div>
          ) : repos.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/30 p-10 text-center">
              <p className="text-sm font-medium text-slate-300">
                No repositories monitored yet.
              </p>
              <p className="mt-1 text-xs text-slate-500">
                Add a public GitHub repository above to fetch open Pull Requests and run Gemini reviews.
              </p>
            </div>
          ) : (
            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
              {repos.map((repo) => {
                const isSelected = repo.id === selectedRepoId;
                return (
                  <div
                    key={repo.id}
                    onClick={() => setSelectedRepoId(repo.id)}
                    className={`cursor-pointer rounded-xl border p-5 transition ${
                      isSelected
                        ? "border-indigo-500/70 bg-slate-900 shadow-lg shadow-indigo-500/10"
                        : "border-slate-800 bg-slate-900/50 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <p className="text-xs text-slate-400">{repo.owner}</p>
                        <h3 className="text-base font-semibold text-white">{repo.name}</h3>
                      </div>
                      <OwnershipBadge mode={repo.ownership_mode} />
                    </div>

                    <div className="mt-4 flex items-center justify-between text-xs text-slate-400">
                      <span>{repo.open_pr_count} open PR(s)</span>
                      <span>
                        {repo.last_synced_at
                          ? `Synced ${new Date(
                              repo.last_synced_at.endsWith("Z") || repo.last_synced_at.includes("+")
                                ? repo.last_synced_at
                                : `${repo.last_synced_at}Z`
                            ).toLocaleTimeString()}`
                          : "Never synced"}
                      </span>
                    </div>

                    <div
                      className="mt-4 flex items-center justify-between border-t border-slate-800 pt-3"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => handleSync(repo.id)}
                        disabled={syncingId === repo.id}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
                      >
                        <RefreshCw
                          className={`h-3.5 w-3.5 ${syncingId === repo.id ? "animate-spin" : ""}`}
                        />
                        Sync Now
                      </button>

                      <div className="flex items-center gap-2">
                        <a
                          href={repo.repo_url}
                          target="_blank"
                          rel="noreferrer"
                          className="rounded-lg p-1.5 text-slate-400 transition hover:bg-slate-800 hover:text-slate-200"
                          title="Open on GitHub"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </a>
                        <button
                          type="button"
                          onClick={() => handleDeleteRepo(repo.id)}
                          className="rounded-lg p-1.5 text-slate-400 transition hover:bg-rose-500/10 hover:text-rose-400"
                          title="Stop monitoring"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Pull Requests Table */}
        {selectedRepo ? (
          <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-3">
                <GitPullRequest className="h-5 w-5 text-indigo-400" />
                <h2 className="text-lg font-semibold text-white">
                  Pull Requests — {selectedRepo.owner}/{selectedRepo.name}
                </h2>
                <OwnershipBadge mode={selectedRepo.ownership_mode} />
              </div>
              <button
                type="button"
                onClick={() => handleSync(selectedRepo.id)}
                disabled={syncingId === selectedRepo.id}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
              >
                <RefreshCw
                  className={`h-3.5 w-3.5 ${syncingId === selectedRepo.id ? "animate-spin" : ""}`}
                />
                Refresh PRs
              </button>
            </div>

            {selectedRepo.ownership_mode !== "owned_writable" ? (
              <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-2.5 text-xs text-amber-200/90">
                <strong>Suggest-Only Mode:</strong> External repository detected (
                <code>permissions.push == false</code>). Direct code commits are disabled; you can
                review diffs, edit AI fix suggestions, copy Markdown, or post review comments.
              </div>
            ) : null}

            <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/50">
              {loadingPrs && prs.length === 0 ? (
                <div className="p-8 text-center text-sm text-slate-400">
                  Loading Pull Requests...
                </div>
              ) : prs.length === 0 ? (
                <div className="p-10 text-center text-sm text-slate-400">
                  No pull requests found for this repository.
                </div>
              ) : (
                <div className="divide-y divide-slate-800/80">
                  {prs.map((pr) => (
                    <div
                      key={pr.id}
                      className="flex flex-col justify-between gap-4 p-5 transition hover:bg-slate-900/90 md:flex-row md:items-center"
                    >
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2.5">
                          <span className="font-mono text-xs text-slate-400">
                            #{pr.pr_number}
                          </span>
                          <Link
                            href={`/prs/${pr.id}`}
                            className="truncate text-base font-semibold text-white hover:text-indigo-300"
                          >
                            {pr.title}
                          </Link>
                          <span
                            className={`rounded px-2 py-0.5 text-[11px] font-medium uppercase ${
                              pr.state === "open"
                                ? "bg-emerald-500/10 text-emerald-300"
                                : "bg-slate-800 text-slate-400"
                            }`}
                          >
                            {pr.state}
                          </span>
                        </div>

                        <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400">
                          <span>by @{pr.author}</span>
                          <span className="font-mono">{pr.head_sha.slice(0, 7)}</span>
                          <ReviewStatusBadge status={pr.review_status} />
                          <span>{pr.finding_count} finding(s)</span>
                        </div>

                        {pr.summary ? (
                          <p className="line-clamp-2 text-xs text-slate-300/90">{pr.summary}</p>
                        ) : null}
                      </div>

                      <div className="flex shrink-0 items-center gap-2.5">
                        <RiskBadge risk={pr.risk_level} />
                        <button
                          type="button"
                          onClick={() => handleTriggerReview(pr.id)}
                          disabled={reviewingPrId === pr.id || pr.review_status === "reviewing"}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
                        >
                          <Sparkles className="h-3.5 w-3.5 text-indigo-400" />
                          Re-Run Review
                        </button>
                        <Link
                          href={`/prs/${pr.id}`}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-indigo-500"
                        >
                          Open Review
                          <ArrowRight className="h-3.5 w-3.5" />
                        </Link>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        ) : null}
      </main>
    </div>
  );
}
