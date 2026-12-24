"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowLeft,
  Check,
  Copy,
  Edit3,
  ExternalLink,
  FileCode2,
  GitCommitHorizontal,
  Lock,
  Send,
  Sparkles,
} from "lucide-react";
import { api, ParsedFilePatch, PullRequestDetail, ReviewFinding } from "@/lib/api";
import {
  OwnershipBadge,
  ReviewStatusBadge,
  RiskBadge,
  SeverityBadge,
} from "@/components/Badges";

function FindingCard({
  finding,
  canApplyChanges,
  onUpdated,
  onRefresh,
}: {
  finding: ReviewFinding;
  canApplyChanges: boolean;
  onUpdated: (updated: ReviewFinding) => void;
  onRefresh: () => Promise<void> | void;
}) {
  const [editing, setEditing] = useState(false);
  const [explanation, setExplanation] = useState(finding.explanation);
  const [suggestedCode, setSuggestedCode] = useState(finding.suggested_code ?? "");
  const [saving, setSaving] = useState(false);
  const [posting, setPosting] = useState(false);
  const [applying, setApplying] = useState(false);
  const [copied, setCopied] = useState(false);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setExplanation(finding.explanation);
    setSuggestedCode(finding.suggested_code ?? "");
  }, [finding]);

  function buildMarkdown() {
    const lines = [
      `**[${finding.severity.toUpperCase()} | ${finding.category}] ${finding.title}**`,
      `File: \`${finding.file_path}\` (Line ${finding.line_number})`,
      "",
      explanation,
    ];
    if (suggestedCode.trim()) {
      lines.push("", "```suggestion", suggestedCode.replace(/\n$/, ""), "```");
    }
    return lines.join("\n");
  }

  async function handleActionError(err: unknown, fallback: string) {
    const msg = err instanceof Error ? err.message : fallback;
    if (msg.toLowerCase().includes("finding not found")) {
      setEditing(false);
      await onRefresh();
      return;
    }
    setActionError(msg);
  }

  async function handleSaveEdit() {
    setSaving(true);
    setActionError(null);
    setActionMsg(null);
    try {
      const updated = await api.updateFinding(finding.id, {
        explanation,
        suggested_code: suggestedCode,
      });
      onUpdated(updated);
      setEditing(false);
      setActionMsg("Saved finding edits.");
    } catch (err) {
      await handleActionError(err, "Failed to save edits");
    } finally {
      setSaving(false);
    }
  }

  async function handleCopy() {
    await navigator.clipboard.writeText(buildMarkdown());
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  async function handlePostToGitHub() {
    setPosting(true);
    setActionError(null);
    setActionMsg(null);
    try {
      const res = await api.postFindingToGitHub(finding.id);
      onUpdated({ ...finding, posted_to_github: res.posted_to_github });
      setActionMsg(
        res.comment_url
          ? `Posted to GitHub (${res.mode}).`
          : "Posted suggestion comment to GitHub."
      );
    } catch (err) {
      await handleActionError(err, "Failed to post to GitHub");
    } finally {
      setPosting(false);
    }
  }

  async function handleApplyFix() {
    setApplying(true);
    setActionError(null);
    setActionMsg(null);
    try {
      const res = await api.applyFindingToBranch(finding.id);
      onUpdated({ ...finding, posted_to_github: true });
      setActionMsg(
        `Applied fix commit ${res.commit_sha ? res.commit_sha.slice(0, 7) : ""} to PR branch.`
      );
    } catch (err) {
      await handleActionError(err, "Failed to apply fix");
    } finally {
      setApplying(false);
    }
  }

  return (
    <div className="rounded-xl border border-slate-700/80 bg-[#0d1424] p-4 shadow-md">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <SeverityBadge severity={finding.severity} />
          <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
            L{finding.line_number}
          </span>
          <span className="rounded bg-indigo-500/10 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
            {finding.source_agent} · {(finding.confidence * 100).toFixed(0)}%
          </span>
          {finding.posted_to_github ? (
            <span className="inline-flex items-center gap-1 rounded bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
              <Check className="h-3 w-3" />
              Posted
            </span>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => setEditing((v) => !v)}
          className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800"
        >
          <Edit3 className="h-3 w-3" />
          {editing ? "Cancel" : "Edit"}
        </button>
      </div>

      <h4 className="mt-2.5 text-sm font-semibold text-white">{finding.title}</h4>

      {editing ? (
        <div className="mt-3 space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-400">Explanation</label>
            <textarea
              rows={3}
              value={explanation}
              onChange={(e) => setExplanation(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 text-xs text-slate-100 outline-none focus:border-indigo-500"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-400">
              Suggested Code Patch
            </label>
            <textarea
              rows={4}
              value={suggestedCode}
              onChange={(e) => setSuggestedCode(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-xs text-emerald-200 outline-none focus:border-indigo-500"
            />
          </div>
          <button
            type="button"
            onClick={handleSaveEdit}
            disabled={saving}
            className="rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {saving ? "Saving..." : "Save Edits"}
          </button>
        </div>
      ) : (
        <>
          <p className="mt-1.5 text-xs leading-relaxed text-slate-300">{finding.explanation}</p>
          {finding.suggested_code ? (
            <div className="mt-3 overflow-hidden rounded-lg border border-emerald-500/25 bg-slate-950">
              <div className="border-b border-slate-800 bg-emerald-500/10 px-3 py-1 text-[11px] font-medium text-emerald-300">
                Suggested Fix
              </div>
              <pre className="overflow-x-auto p-3 font-mono text-xs text-emerald-200">
                {finding.suggested_code}
              </pre>
            </div>
          ) : null}
        </>
      )}

      {actionError ? (
        <p className="mt-2.5 rounded border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-300">
          {actionError}
        </p>
      ) : null}
      {actionMsg ? (
        <p className="mt-2.5 rounded border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5 text-xs text-emerald-300">
          {actionMsg}
        </p>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-3">
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
          {copied ? "Copied Markdown" : "Copy Markdown"}
        </button>

        <button
          type="button"
          onClick={handlePostToGitHub}
          disabled={posting}
          className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1.5 text-xs font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
        >
          <Send className="h-3.5 w-3.5" />
          {posting ? "Posting..." : "Post Suggestion to GitHub"}
        </button>

        {canApplyChanges ? (
          <button
            type="button"
            onClick={handleApplyFix}
            disabled={applying || !finding.suggested_code?.trim()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <GitCommitHorizontal className="h-3.5 w-3.5" />
            {applying ? "Applying..." : "Apply Fix to Branch"}
          </button>
        ) : (
          <span
            title="Disabled for external repositories (Suggest-Only mode)"
            className="inline-flex cursor-not-allowed items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/80 px-3 py-1.5 text-xs text-slate-500"
          >
            <Lock className="h-3.5 w-3.5" />
            Apply Fix (Owner Only)
          </span>
        )}
      </div>
    </div>
  );
}

function FileDiffSection({
  file,
  findings,
  canApplyChanges,
  onUpdatedFinding,
  onRefresh,
}: {
  file: ParsedFilePatch;
  findings: ReviewFinding[];
  canApplyChanges: boolean;
  onUpdatedFinding: (updated: ReviewFinding) => void;
  onRefresh: () => Promise<void> | void;
}) {
  const findingsByLine = useMemo(() => {
    const map = new Map<number, ReviewFinding[]>();
    for (const f of findings) {
      const list = map.get(f.line_number) ?? [];
      list.push(f);
      map.set(f.line_number, list);
    }
    return map;
  }, [findings]);

  return (
    <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/60">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-900 px-4 py-3">
        <div className="flex items-center gap-2">
          <FileCode2 className="h-4 w-4 text-indigo-400" />
          <span className="font-mono text-sm font-medium text-white">{file.filename}</span>
          <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] text-slate-400">
            {file.status}
          </span>
        </div>
        <div className="flex items-center gap-3 font-mono text-xs">
          <span className="text-emerald-400">+{file.additions}</span>
          <span className="text-rose-400">-{file.deletions}</span>
          {findings.length > 0 ? (
            <span className="rounded-full bg-indigo-500/20 px-2.5 py-0.5 font-sans text-[11px] font-medium text-indigo-300">
              {findings.length} finding(s)
            </span>
          ) : null}
        </div>
      </div>

      <div className="overflow-x-auto font-mono text-xs">
        {file.lines.map((line, idx) => {
          const lineFindings =
            line.line_number !== null ? findingsByLine.get(line.line_number) ?? [] : [];
          const rowBg =
            line.kind === "hunk"
              ? "bg-indigo-950/40 text-indigo-300"
              : line.kind === "add"
              ? "bg-emerald-500/10 text-emerald-100"
              : line.kind === "remove"
              ? "bg-rose-500/10 text-rose-200"
              : "text-slate-300";

          const prefix =
            line.kind === "add" ? "+" : line.kind === "remove" ? "-" : line.kind === "hunk" ? "" : " ";

          return (
            <div key={idx}>
              <div className={`flex border-b border-slate-800/40 ${rowBg}`}>
                <span className="w-12 shrink-0 select-none border-r border-slate-800/60 px-2 py-1 text-right text-slate-500">
                  {line.old_line_number ?? ""}
                </span>
                <span className="w-12 shrink-0 select-none border-r border-slate-800/60 px-2 py-1 text-right text-slate-500">
                  {line.line_number ?? ""}
                </span>
                <pre className="flex-1 whitespace-pre px-3 py-1">
                  {prefix}
                  {line.content}
                </pre>
              </div>
              {lineFindings.length > 0 ? (
                <div className="space-y-3 border-b border-slate-800 bg-slate-950/80 p-4 font-sans">
                  {lineFindings.map((f) => (
                    <FindingCard
                      key={f.id}
                      finding={f}
                      canApplyChanges={canApplyChanges}
                      onUpdated={onUpdatedFinding}
                      onRefresh={onRefresh}
                    />
                  ))}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default function PullRequestReviewPage() {
  const params = useParams<{ id: string }>();
  const prId = Number(params.id);

  const [pr, setPr] = useState<PullRequestDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [triggering, setTriggering] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadDetail = useCallback(async () => {
    if (!prId) return;
    try {
      const data = await api.getPRDetail(prId);
      setPr(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load Pull Request");
    } finally {
      setLoading(false);
    }
  }, [prId]);

  useEffect(() => {
    loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (!pr) return;
    if (pr.review_status !== "pending" && pr.review_status !== "reviewing") return;
    const timer = setInterval(loadDetail, 3500);
    return () => clearInterval(timer);
  }, [pr, loadDetail]);

  async function handleRerun() {
    if (!pr) return;
    setTriggering(true);
    setError(null);
    try {
      await api.triggerPRReview(pr.id);
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to trigger review");
    } finally {
      setTriggering(false);
    }
  }

  function handleFindingUpdated(updated: ReviewFinding) {
    setPr((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        findings: prev.findings.map((f) => (f.id === updated.id ? updated : f)),
      };
    });
  }

  if (loading) {
    return (
      <div className="mx-auto max-w-6xl p-8 text-sm text-slate-400">
        Loading Pull Request workspace...
      </div>
    );
  }

  if (error || !pr) {
    return (
      <div className="mx-auto max-w-4xl space-y-4 p-8">
        <Link href="/" className="inline-flex items-center gap-2 text-sm text-indigo-400">
          <ArrowLeft className="h-4 w-4" />
          Back to Dashboard
        </Link>
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-5 text-sm text-rose-300">
          {error || "Pull Request not found."}
        </div>
      </div>
    );
  }

  const matchedFindingIds = new Set<number>();
  for (const file of pr.files) {
    const valid = new Set(file.valid_lines);
    for (const f of pr.findings) {
      if (f.file_path === file.filename && valid.has(f.line_number)) {
        matchedFindingIds.add(f.id);
      }
    }
  }
  const unanchoredFindings = pr.findings.filter((f) => !matchedFindingIds.has(f.id));

  return (
    <div className="min-h-screen pb-16">
      <header className="border-b border-slate-800 bg-[#0b1120]/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <div className="space-y-1">
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 text-xs font-medium text-indigo-400 hover:text-indigo-300"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              Back to Repositories
            </Link>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="font-mono text-sm text-slate-400">
                {pr.repo_owner}/{pr.repo_name} #{pr.pr_number}
              </span>
              <h1 className="text-lg font-semibold text-white">{pr.title}</h1>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <OwnershipBadge mode={pr.ownership_mode} />
            <RiskBadge risk={pr.risk_level} />
            <button
              type="button"
              onClick={handleRerun}
              disabled={triggering || pr.review_status === "reviewing"}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              <Sparkles className="h-3.5 w-3.5" />
              Re-Run Gemini Review
            </button>
            <a
              href={pr.html_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-xs font-medium text-slate-200 hover:bg-slate-700"
            >
              View on GitHub
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-6 px-6 py-8">
        {/* Summary & Guardrail Banner */}
        <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <ReviewStatusBadge status={pr.review_status} />
              <span className="text-xs text-slate-400">
                Author @{pr.author} · Commit{" "}
                <code className="font-mono text-slate-300">{pr.head_sha.slice(0, 7)}</code>
              </span>
            </div>
            <span className="text-xs font-medium text-slate-300">
              {pr.findings.length} validated finding(s) across {pr.files.length} file(s)
            </span>
          </div>

          <p className="mt-3 text-sm leading-relaxed text-slate-200">
            {pr.summary || "AI review summary will appear here once analysis completes."}
          </p>

          {!pr.can_apply_changes ? (
            <div className="mt-4 rounded-xl border border-amber-500/25 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
              <strong>External Repo Guardrail Active:</strong> Direct branch commits are blocked
              because you do not have push permissions on this repository. Edit suggestions, copy
              Markdown, or manually post review comments.
            </div>
          ) : null}
        </section>

        {/* Fallback cards if any finding wasn't matched to a displayed hunk */}
        {unanchoredFindings.length > 0 ? (
          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
              Additional Findings
            </h2>
            <div className="space-y-3">
              {unanchoredFindings.map((f) => (
                <FindingCard
                  key={f.id}
                  finding={f}
                  canApplyChanges={pr.can_apply_changes}
                  onUpdated={handleFindingUpdated}
                  onRefresh={loadDetail}
                />
              ))}
            </div>
          </section>
        ) : null}

        {/* Diffs + Inline Finding Cards */}
        <section className="space-y-5">
          <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
            Changed Files & Inline Suggestions
          </h2>
          {pr.files.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-8 text-center text-sm text-slate-400">
              No reviewable diff patches found for this PR.
            </div>
          ) : (
            pr.files.map((file) => (
              <FileDiffSection
                key={file.filename}
                file={file}
                findings={pr.findings.filter((f) => f.file_path === file.filename)}
                canApplyChanges={pr.can_apply_changes}
                onUpdatedFinding={handleFindingUpdated}
                onRefresh={loadDetail}
              />
            ))
          )}
        </section>
      </main>
    </div>
  );
}
