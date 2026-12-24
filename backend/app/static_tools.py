"""Run Ruff and Bandit static pre-checks safely on changed Python diff snippets."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from app.agent.schemas import Finding
from app.diff_parser import ParsedFilePatch

# Ruff codes that frequently trigger false positives on isolated hunk fragments
IGNORED_FRAGMENT_RUFF_CODES = {"E999", "F821", "F401", "E402", "I001", "W292"}


def _materialize_python_fragment(parsed_file: ParsedFilePatch) -> str | None:
    """
    Reconstruct a temporary Python source string preserving line numbers from the patch.
    Returns None if there are no added Python lines.
    """
    if not parsed_file.added_lines:
        return None

    max_line = max(parsed_file.valid_lines or parsed_file.added_lines.keys())
    buffer = [""] * max_line
    for line in parsed_file.lines:
        if line.line_number is not None and line.kind in {"add", "context"}:
            if 1 <= line.line_number <= max_line:
                buffer[line.line_number - 1] = line.content
    return "\n".join(buffer) + "\n"


def _run_ruff(target_file: Path, repo_rel_path: str, added_lines: set[int]) -> list[Finding]:
    """Run ruff check --output-format json on a materialized file."""
    findings: list[Finding] = []
    cmd = [sys.executable, "-m", "ruff", "check", "--output-format", "json", str(target_file)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return findings

    if not proc.stdout.strip():
        return findings

    try:
        items = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return findings

    for item in items:
        code = item.get("code") or ""
        if code in IGNORED_FRAGMENT_RUFF_CODES:
            continue
        loc = item.get("location") or {}
        row = int(loc.get("row") or 0)
        if row not in added_lines:
            continue
        message = item.get("message") or f"Ruff {code} issue"
        findings.append(
            Finding(
                file_path=repo_rel_path,
                line_number=row,
                severity="warning",
                category="quality",
                title=f"Ruff {code}: {message[:90]}",
                explanation=f"Static analyzer Ruff flagged `{code}`: {message}",
                confidence=0.92,
                source_agent="static",
            )
        )
    return findings


def _run_bandit(target_file: Path, repo_rel_path: str, added_lines: set[int]) -> list[Finding]:
    """Run bandit -f json on a materialized file for security pre-checks."""
    findings: list[Finding] = []
    cmd = [sys.executable, "-m", "bandit", "-f", "json", "-q", str(target_file)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return findings

    if not proc.stdout.strip():
        return findings

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return findings

    for issue in payload.get("results", []):
        row = int(issue.get("line_number") or 0)
        if row not in added_lines:
            continue
        sev_raw = str(issue.get("issue_severity", "MEDIUM")).upper()
        severity = "critical" if sev_raw == "HIGH" else "warning"
        conf_raw = str(issue.get("issue_confidence", "MEDIUM")).upper()
        confidence = 0.92 if conf_raw == "HIGH" else 0.82
        test_id = issue.get("test_id", "B000")
        text = issue.get("issue_text", "Potential security issue detected by Bandit.")
        findings.append(
            Finding(
                file_path=repo_rel_path,
                line_number=row,
                severity=severity,
                category="security",
                title=f"Bandit {test_id}: {text[:85]}",
                explanation=f"Bandit security check `{test_id}` ({sev_raw}): {text}",
                confidence=confidence,
                source_agent="static",
            )
        )
    return findings


def run_static_checks(parsed_files: list[ParsedFilePatch]) -> list[Finding]:
    """Run Ruff and Bandit across changed Python files in the PR."""
    all_findings: list[Finding] = []
    py_files = [f for f in parsed_files if f.filename.endswith(".py") and f.added_lines]
    if not py_files:
        return all_findings

    with tempfile.TemporaryDirectory(prefix="pr_static_") as tmpdir:
        root = Path(tmpdir)
        for idx, pf in enumerate(py_files):
            source = _materialize_python_fragment(pf)
            if not source:
                continue
            tmp_file = root / f"file_{idx}.py"
            tmp_file.write_text(source, encoding="utf-8")
            added_set = set(pf.added_lines.keys())
            all_findings.extend(_run_ruff(tmp_file, pf.filename, added_set))
            all_findings.extend(_run_bandit(tmp_file, pf.filename, added_set))

    return all_findings
