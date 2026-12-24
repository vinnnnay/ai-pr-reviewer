"""Unit tests for unified diff parsing and file filtering."""

from app.diff_parser import (
    format_diff_for_llm,
    parse_pr_files,
    parse_unified_patch,
    should_ignore_file,
)


def test_should_ignore_lockfiles_and_binaries() -> None:
    assert should_ignore_file("package-lock.json") is True
    assert should_ignore_file("backend/uv.lock") is True
    assert should_ignore_file("frontend/dist/bundle.js") is True
    assert should_ignore_file("assets/logo.png") is True
    assert should_ignore_file("backend/app/main.py") is False
    assert should_ignore_file("frontend/src/app/page.tsx") is False


def test_parse_unified_patch_line_numbers() -> None:
    patch = (
        "@@ -10,4 +10,5 @@ def calculate(x):\n"
        "     total = x + 1\n"
        "-    return total\n"
        "+    if total < 0:\n"
        "+        return 0\n"
        "+    return total\n"
    )
    valid_lines, added_lines, lines = parse_unified_patch(patch)

    assert valid_lines == {10, 11, 12, 13}
    assert added_lines == {
        11: "    if total < 0:",
        12: "        return 0",
        13: "    return total",
    }
    kinds = [line.kind for line in lines]
    assert kinds == ["hunk", "context", "remove", "add", "add", "add"]


def test_parse_pr_files_filters_ignored_and_formats_for_llm() -> None:
    raw_files = [
        {
            "filename": "package-lock.json",
            "status": "modified",
            "additions": 500,
            "deletions": 200,
            "patch": "@@ -1,1 +1,1 @@\n-a\n+b",
        },
        {
            "filename": "src/auth.py",
            "status": "modified",
            "additions": 2,
            "deletions": 0,
            "patch": "@@ -1,1 +1,3 @@\n def login(user):\n+    if not user:\n+        return False",
        },
    ]

    parsed = parse_pr_files(raw_files)
    assert len(parsed) == 1
    assert parsed[0].filename == "src/auth.py"
    assert parsed[0].valid_lines == {1, 2, 3}

    rendered = format_diff_for_llm(parsed)
    assert "=== FILE: src/auth.py" in rendered
    assert "L2 +     if not user:" in rendered
    assert "package-lock.json" not in rendered
