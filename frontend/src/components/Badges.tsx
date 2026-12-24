"use client";

import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Lock,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  XCircle,
} from "lucide-react";

export function OwnershipBadge({ mode }: { mode: string }) {
  if (mode === "owned_writable") {
    return (
      <span
        title="You have write access and can commit approved fixes directly to PR branches."
        className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300"
      >
        <ShieldCheck className="h-3.5 w-3.5" />
        Write access
      </span>
    );
  }
  return (
    <span
      title="Read-only access: you can edit, copy, or post review comments, while direct commits are disabled."
      className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-0.5 text-xs font-medium text-slate-300"
    >
      <Lock className="h-3.5 w-3.5 text-slate-400" />
      Read-only
    </span>
  );
}

export function RiskBadge({ risk }: { risk: string | null }) {
  if (!risk) {
    return (
      <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/80 px-2.5 py-0.5 text-xs font-medium text-slate-400">
        Pending
      </span>
    );
  }
  const styles: Record<string, string> = {
    high: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    medium: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    low: "border-emerald-500/40 bg-emerald-500/15 text-emerald-300",
  };
  const labels: Record<string, string> = {
    high: "High risk",
    medium: "Medium risk",
    low: "Low risk",
  };
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-medium ${
        styles[risk] || styles.low
      }`}
    >
      {risk === "high" ? <ShieldAlert className="h-3 w-3" /> : null}
      {labels[risk] || `${risk} risk`}
    </span>
  );
}

export function ReviewStatusBadge({ status }: { status: string }) {
  switch (status) {
    case "completed":
      return (
        <span className="inline-flex items-center gap-1 text-xs font-medium text-emerald-400">
          <CheckCircle2 className="h-3.5 w-3.5" />
          Reviewed
        </span>
      );
    case "reviewing":
      return (
        <span className="inline-flex items-center gap-1 text-xs font-medium text-indigo-400">
          <Sparkles className="h-3.5 w-3.5 animate-pulse" />
          Reviewing...
        </span>
      );
    case "failed":
      return (
        <span className="inline-flex items-center gap-1 text-xs font-medium text-rose-400">
          <XCircle className="h-3.5 w-3.5" />
          Needs retry
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-400">
          <Clock className="h-3.5 w-3.5" />
          Queued
        </span>
      );
  }
}

export function SeverityBadge({ severity }: { severity: string }) {
  const styles: Record<string, string> = {
    critical: "border-rose-500/40 bg-rose-500/15 text-rose-300",
    warning: "border-amber-500/40 bg-amber-500/15 text-amber-300",
    suggestion: "border-sky-500/40 bg-sky-500/15 text-sky-300",
  };
  return (
    <span
      className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-semibold capitalize tracking-wide ${
        styles[severity] || styles.suggestion
      }`}
    >
      {severity === "critical" ? <AlertTriangle className="h-3 w-3" /> : null}
      {severity}
    </span>
  );
}
