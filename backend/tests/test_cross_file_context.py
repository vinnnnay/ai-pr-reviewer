"""Tests for cross-file import resolution, GitHub file-read tools, and context boundaries."""

import base64

import httpx
import pytest

from app.agent.graph import create_repo_context_tools, run_pr_review
from app.agent.schemas import AgentFindings, CriticSynthesis, Finding
from app.diff_parser import extract_cross_file_targets, parse_pr_files
from app.github_client import GitHubClient


def test_extract_cross_file_targets_for_python_and_ts() -> None:
    raw_files = [
        {
            "filename": "backend/app/service.py",
            "status": "modified",
            "additions": 3,
            "deletions": 0,
            "patch": (
                "@@ -1,1 +1,4 @@\n"
                "+from app.utils import sanitize_url\n"
                "+from .helper import parse_id\n"
                " def run(x):\n"
                "     return sanitize_url(x)\n"
            ),
        },
        {
            "filename": "frontend/src/app/page.tsx",
            "status": "modified",
            "additions": 2,
            "deletions": 0,
            "patch": (
                "@@ -1,1 +1,3 @@\n"
                '+import { api } from "@/lib/api";\n'
                " export default function Page() {}\n"
            ),
        },
    ]
    repo_paths = [
        "backend/app/service.py",
        "backend/app/utils.py",
        "backend/app/helper.py",
        "backend/tests/test_service.py",
        "frontend/src/lib/api.ts",
    ]

    parsed = parse_pr_files(raw_files)
    targets = extract_cross_file_targets(parsed, repo_paths=repo_paths, max_targets=6)

    assert "backend/app/utils.py" in targets
    assert "backend/app/helper.py" in targets
    assert "backend/tests/test_service.py" in targets
    assert "frontend/src/lib/api.ts" in targets
    assert "backend/app/service.py" not in targets


@pytest.mark.asyncio
async def test_github_client_file_read_and_tree_tools() -> None:
    helper_code = "def sanitize_url(url: str | None) -> str:\n    return url or ''\n"
    b64_helper = base64.b64encode(helper_code.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octo/app/git/trees/sha123":
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "app/main.py", "type": "blob"},
                        {"path": "app/helper.py", "type": "blob"},
                        {"path": "tests/test_main.py", "type": "blob"},
                    ]
                },
            )
        if request.url.path == "/repos/octo/app/contents/app/helper.py":
            return httpx.Response(
                200,
                json={"type": "file", "content": b64_helper},
            )
        return httpx.Response(404, json={"message": "Not Found"})

    gh = GitHubClient(token="tok", transport=httpx.MockTransport(handler))
    paths = await gh.list_repo_paths("octo", "app", "sha123")
    assert paths == ["app/main.py", "app/helper.py", "tests/test_main.py"]

    content = await gh.get_file_content("octo", "app", "app/helper.py", "sha123")
    assert content is not None and "def sanitize_url" in content
    assert await gh.get_file_content("octo", "app", "app/missing.py", "sha123") is None

    tools = create_repo_context_tools(
        github_client=gh,
        owner="octo",
        name="app",
        head_sha="sha123",
        repo_paths=paths,
    )
    read_tool, list_tool = tools[0], tools[1]
    assert "def sanitize_url" in await read_tool.ainvoke({"path": "app/helper.py"})
    assert "tests/test_main.py" in await list_tool.ainvoke({"prefix": "tests/"})


@pytest.mark.asyncio
async def test_run_pr_review_prefetches_cross_file_context_and_blocks_readonly_findings() -> None:
    helper_code = "def get_token() -> str | None:\n    return None\n"
    b64_helper = base64.b64encode(helper_code.encode("utf-8")).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octo/app/git/trees/head123":
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": "app/main.py", "type": "blob"},
                        {"path": "app/helper.py", "type": "blob"},
                        {"path": "tests/test_main.py", "type": "blob"},
                    ]
                },
            )
        if request.url.path == "/repos/octo/app/contents/app/helper.py":
            return httpx.Response(200, json={"type": "file", "content": b64_helper})
        if request.url.path == "/repos/octo/app/contents/tests/test_main.py":
            b64_test = base64.b64encode(b"def test_ok(): pass\n").decode("ascii")
            return httpx.Response(200, json={"type": "file", "content": b64_test})
        return httpx.Response(404)

    gh = GitHubClient(token="tok", transport=httpx.MockTransport(handler))
    raw_files = [
        {
            "filename": "app/main.py",
            "status": "modified",
            "additions": 2,
            "deletions": 0,
            "patch": (
                "@@ -1,1 +1,3 @@\n"
                "+from app.helper import get_token\n"
                " def auth_header():\n"
                "+    return get_token().strip()\n"
            ),
        }
    ]

    captured_prompts: list[str] = []

    async def mock_runner(system_prompt: str, user_prompt: str, schema: type):
        captured_prompts.append(user_prompt)
        if schema is CriticSynthesis:
            return (
                CriticSynthesis(summary="Catches cross-file None return bug.", risk_level="high"),
                {"input_tokens": 50, "output_tokens": 15, "total_tokens": 65},
            )
        if "Bug & Logic Reviewer" in system_prompt:
            return (
                AgentFindings(
                    findings=[
                        Finding(
                            file_path="app/main.py",
                            line_number=3,
                            severity="critical",
                            category="bug",
                            title="Cross-file None dereference on get_token()",
                            explanation="app/helper.py get_token() can return None.",
                            confidence=0.94,
                            source_agent="bug",
                        ),
                        # Emitting a finding on the read-only helper MUST be dropped by critic
                        Finding(
                            file_path="app/helper.py",
                            line_number=2,
                            severity="warning",
                            category="quality",
                            title="Should be filtered out",
                            explanation="Read-only file is not part of the PR diff.",
                            confidence=0.95,
                            source_agent="bug",
                        ),
                    ]
                ),
                {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
            )
        return (
            AgentFindings(findings=[]),
            {"input_tokens": 40, "output_tokens": 10, "total_tokens": 50},
        )

    output = await run_pr_review(
        pr_title="Use helper get_token",
        pr_author="alice",
        raw_files=raw_files,
        repo_owner="octo",
        repo_name="app",
        head_sha="head123",
        github_client=gh,
        structured_runner=mock_runner,
    )

    assert any("RELATED FILE (READ-ONLY CONTEXT): app/helper.py" in p for p in captured_prompts)
    assert any("def get_token() -> str | None:" in p for p in captured_prompts)
    assert len(output.findings) == 1
    assert output.findings[0].file_path == "app/main.py"
    assert output.findings[0].line_number == 3
