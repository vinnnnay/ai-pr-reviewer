"""Unified diff parsing, file filtering, and line-number validation."""

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

IGNORED_EXACT_NAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
    "Cargo.lock",
    "composer.lock",
    "Gemfile.lock",
}

IGNORED_PREFIXES = (
    "dist/",
    "build/",
    ".next/",
    "node_modules/",
    "vendor/",
    "coverage/",
)

IGNORED_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".svg",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp4",
    ".mp3",
    ".pyc",
    ".so",
    ".dll",
    ".exe",
    ".lock",
    ".min.js",
    ".min.css",
}


@dataclass
class DiffLine:
    """Represents a parsed line in a unified diff patch."""

    line_number: int | None
    old_line_number: int | None
    kind: str  # "context" | "add" | "remove" | "hunk"
    content: str


@dataclass
class ParsedFilePatch:
    """Parsed PR file entry with valid right-side diff line numbers and added lines."""

    filename: str
    status: str
    additions: int = 0
    deletions: int = 0
    patch: str = ""
    valid_lines: set[int] = field(default_factory=set)
    added_lines: dict[int, str] = field(default_factory=dict)
    lines: list[DiffLine] = field(default_factory=list)


def should_ignore_file(filename: str) -> bool:
    """Return True if a changed file is a lockfile, build artifact, or binary asset."""
    normalized = filename.replace("\\", "/").lstrip("./")
    path = PurePosixPath(normalized)

    if path.name in IGNORED_EXACT_NAMES:
        return True
    if any(
        normalized.startswith(prefix) or f"/{prefix}" in normalized for prefix in IGNORED_PREFIXES
    ):
        return True
    lower = normalized.lower()
    if any(lower.endswith(ext) for ext in IGNORED_EXTENSIONS):
        return True
    return False


def parse_unified_patch(patch: str) -> tuple[set[int], dict[int, str], list[DiffLine]]:
    """
    Parse a GitHub unified diff patch into:
    - valid_lines: right-side (new file) line numbers appearing in hunks (added or context lines)
    - added_lines: mapping of new line_number -> line text (without leading '+')
    - lines: structured DiffLine entries for UI rendering & LLM line numbering
    """
    valid_lines: set[int] = set()
    added_lines: dict[int, str] = {}
    parsed_lines: list[DiffLine] = []

    if not patch:
        return valid_lines, added_lines, parsed_lines

    old_line = 0
    new_line = 0
    in_hunk = False

    for raw_line in patch.splitlines():
        match = HUNK_HEADER_RE.match(raw_line)
        if match:
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            in_hunk = True
            parsed_lines.append(
                DiffLine(line_number=None, old_line_number=None, kind="hunk", content=raw_line)
            )
            continue

        if not in_hunk:
            continue

        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            text = raw_line[1:]
            valid_lines.add(new_line)
            added_lines[new_line] = text
            parsed_lines.append(
                DiffLine(line_number=new_line, old_line_number=None, kind="add", content=text)
            )
            new_line += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            text = raw_line[1:]
            parsed_lines.append(
                DiffLine(line_number=None, old_line_number=old_line, kind="remove", content=text)
            )
            old_line += 1
        elif raw_line.startswith("\\"):
            # "\ No newline at end of file"
            continue
        else:
            text = raw_line[1:] if raw_line.startswith(" ") else raw_line
            valid_lines.add(new_line)
            parsed_lines.append(
                DiffLine(
                    line_number=new_line,
                    old_line_number=old_line,
                    kind="context",
                    content=text,
                )
            )
            old_line += 1
            new_line += 1

    return valid_lines, added_lines, parsed_lines


def parse_pr_files(raw_files: list[dict], max_files: int = 30) -> list[ParsedFilePatch]:
    """Filter non-reviewable files and parse patches with valid target line numbers."""
    parsed: list[ParsedFilePatch] = []
    for item in raw_files:
        filename = item.get("filename", "")
        if not filename or should_ignore_file(filename):
            continue
        patch = item.get("patch") or ""
        valid_lines, added_lines, lines = parse_unified_patch(patch)
        if not patch and item.get("status") != "removed":
            # Binary or huge file omitted by GitHub API
            continue
        parsed.append(
            ParsedFilePatch(
                filename=filename,
                status=item.get("status", "modified"),
                additions=int(item.get("additions", 0)),
                deletions=int(item.get("deletions", 0)),
                patch=patch,
                valid_lines=valid_lines,
                added_lines=added_lines,
                lines=lines,
            )
        )
        if len(parsed) >= max_files:
            break
    return parsed


def format_diff_for_llm(files: list[ParsedFilePatch], max_chars: int = 36000) -> str:
    """Render numbered diff lines clearly so LLMs emit accurate line_number citations."""
    chunks: list[str] = []
    total_chars = 0

    for f in files:
        header = f"=== FILE: {f.filename} (status={f.status}, +{f.additions}/-{f.deletions}) ==="
        body_lines = [header]
        for line in f.lines:
            if line.kind == "hunk":
                body_lines.append(line.content)
            elif line.kind == "add":
                body_lines.append(f"L{line.line_number} + {line.content}")
            elif line.kind == "remove":
                body_lines.append(f"   - {line.content}")
            else:
                body_lines.append(f"L{line.line_number}   {line.content}")

        block = "\n".join(body_lines)
        if total_chars + len(block) > max_chars:
            remaining = max_chars - total_chars
            if remaining > 200:
                chunks.append(block[:remaining] + "\n... [diff truncated]")
            break
        chunks.append(block)
        total_chars += len(block) + 2

    return "\n\n".join(chunks)


PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\.{1,3}[A-Za-z0-9_.]*|[A-Za-z0-9_.]+)\s+import\s+")
PY_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z0-9_.]+)")
JS_IMPORT_RE = re.compile(
    r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)["']([^"']+)["']"""
)


def _candidate_extensions(path_stem: str) -> list[str]:
    return [
        path_stem,
        f"{path_stem}.py",
        f"{path_stem}/__init__.py",
        f"{path_stem}.ts",
        f"{path_stem}.tsx",
        f"{path_stem}.js",
        f"{path_stem}.jsx",
        f"{path_stem}/index.ts",
        f"{path_stem}/index.tsx",
        f"{path_stem}/index.js",
    ]


def extract_cross_file_targets(
    parsed_files: list[ParsedFilePatch],
    repo_paths: list[str] | None = None,
    max_targets: int = 5,
) -> list[str]:
    """
    Identify imported modules and matching test files referenced by changed PR hunks
    so reviewers can inspect cross-file callers/callees and existing test suites.
    """
    changed_set = {pf.filename for pf in parsed_files}
    repo_set = set(repo_paths or [])
    candidates: list[str] = []

    def _add_candidate(path: str) -> None:
        normalized = posixpath.normpath(path).lstrip("./")
        if not normalized or normalized.startswith("..") or normalized in changed_set:
            return
        if should_ignore_file(normalized):
            return
        if normalized not in candidates:
            candidates.append(normalized)

    for pf in parsed_files:
        file_dir = posixpath.dirname(pf.filename)
        src_lines = [line.content for line in pf.lines if line.kind in {"add", "context"}]

        for raw in src_lines:
            # Python imports
            m_from = PY_FROM_IMPORT_RE.match(raw)
            if m_from:
                mod = m_from.group(1)
                if mod.startswith("."):
                    dots = len(mod) - len(mod.lstrip("."))
                    rest = mod.lstrip(".").replace(".", "/")
                    base_dir = file_dir
                    for _ in range(max(0, dots - 1)):
                        base_dir = posixpath.dirname(base_dir)
                    joined = posixpath.join(base_dir, rest) if rest else base_dir
                    for opt in _candidate_extensions(joined):
                        if not repo_set or opt in repo_set:
                            _add_candidate(opt)
                            break
                else:
                    mod_path = mod.replace(".", "/")
                    for prefix in ("", "backend/", "src/"):
                        for opt in _candidate_extensions(f"{prefix}{mod_path}"):
                            if opt in repo_set:
                                _add_candidate(opt)
                                break

            m_imp = PY_IMPORT_RE.match(raw)
            if m_imp and pf.filename.endswith(".py"):
                mod_path = m_imp.group(1).replace(".", "/")
                for prefix in ("", "backend/", "src/"):
                    for opt in _candidate_extensions(f"{prefix}{mod_path}"):
                        if opt in repo_set:
                            _add_candidate(opt)
                            break

            # JS/TS imports
            for js_spec in JS_IMPORT_RE.findall(raw):
                if js_spec.startswith("."):
                    joined = posixpath.join(file_dir, js_spec)
                    for opt in _candidate_extensions(joined):
                        if not repo_set or opt in repo_set:
                            _add_candidate(opt)
                            break
                elif js_spec.startswith("@/"):
                    rel = js_spec[2:]
                    for prefix in ("src/", "frontend/src/", ""):
                        for opt in _candidate_extensions(f"{prefix}{rel}"):
                            if opt in repo_set:
                                _add_candidate(opt)
                                break

        # Matching existing test files in repo tree
        stem = PurePosixPath(pf.filename).stem
        if stem and not stem.startswith("test_") and ".test" not in pf.filename:
            test_markers = (
                f"test_{stem}.py",
                f"{stem}_test.py",
                f"{stem}.test.ts",
                f"{stem}.test.tsx",
                f"{stem}.spec.ts",
                f"{stem}.test.js",
            )
            for repo_path in repo_paths or []:
                if PurePosixPath(repo_path).name in test_markers:
                    _add_candidate(repo_path)

        if len(candidates) >= max_targets:
            break

    return candidates[:max_targets]


def format_cross_file_context(files_by_path: dict[str, str], max_chars: int = 18000) -> str:
    """Format fetched cross-file repository context with clear read-only boundaries."""
    if not files_by_path:
        return ""

    blocks: list[str] = []
    total = 0
    for path, content in files_by_path.items():
        numbered = "\n".join(
            f"L{idx}: {line}" for idx, line in enumerate(content.splitlines(), start=1)
        )
        block = f"=== RELATED FILE (READ-ONLY CONTEXT): {path} ===\n{numbered}"
        if total + len(block) > max_chars:
            remaining = max_chars - total
            if remaining > 250:
                blocks.append(block[:remaining] + "\n... [context truncated]")
            break
        blocks.append(block)
        total += len(block) + 2

    return "\n\n".join(blocks)
