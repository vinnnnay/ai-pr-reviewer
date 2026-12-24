"""Tests for GitHub client ETag polling, ownership guardrails, and FastAPI endpoints."""

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.github_client import GitHubClient, parse_github_repo_url
from app.main import app, get_github_client
from app.models import MonitoredRepo, PullRequest, ReviewFinding


def test_parse_github_repo_url_variants() -> None:
    assert parse_github_repo_url("https://github.com/fastapi/fastapi") == (
        "fastapi",
        "fastapi",
        "https://github.com/fastapi/fastapi",
    )
    assert parse_github_repo_url("https://github.com/tiangolo/sqlmodel.git") == (
        "tiangolo",
        "sqlmodel",
        "https://github.com/tiangolo/sqlmodel",
    )
    assert parse_github_repo_url("pallets/flask") == (
        "pallets",
        "flask",
        "https://github.com/pallets/flask",
    )
    with pytest.raises(ValueError):
        parse_github_repo_url("https://gitlab.com/org/repo")


@pytest.mark.asyncio
async def test_github_client_etag_304_handling() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.headers.get("If-None-Match") == '"etag-v1"':
            return httpx.Response(304, headers={"ETag": '"etag-v1"'})
        return httpx.Response(
            200,
            headers={"ETag": '"etag-v1"'},
            json=[
                {
                    "number": 42,
                    "title": "Fix race condition",
                    "user": {"login": "alice"},
                    "head": {"sha": "abc1234", "ref": "fix-race"},
                    "html_url": "https://github.com/octo/demo/pull/42",
                }
            ],
        )

    client = GitHubClient(token="", transport=httpx.MockTransport(handler))
    pulls, etag, not_modified = await client.list_open_pulls("octo", "demo", etag=None)
    assert not_modified is False
    assert etag == '"etag-v1"'
    assert pulls is not None and len(pulls) == 1

    pulls2, etag2, not_modified2 = await client.list_open_pulls("octo", "demo", etag=etag)
    assert not_modified2 is True
    assert pulls2 is None
    assert etag2 == '"etag-v1"'
    assert calls == 2


def test_api_repo_lifecycle_and_403_external_guardrail(
    client: TestClient,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/repos/octo/public-lib":
            return httpx.Response(
                200,
                json={
                    "name": "public-lib",
                    "owner": {"login": "octo"},
                    "html_url": "https://github.com/octo/public-lib",
                    "default_branch": "main",
                    "permissions": {"push": False},
                },
            )
        if request.method == "GET" and path == "/repos/octo/public-lib/pulls":
            if request.headers.get("If-None-Match") == '"prs-etag-1"':
                return httpx.Response(304, headers={"ETag": '"prs-etag-1"'})
            return httpx.Response(
                200,
                headers={"ETag": '"prs-etag-1"'},
                json=[
                    {
                        "number": 7,
                        "title": "Improve parser",
                        "user": {"login": "contrib"},
                        "head": {"sha": "deadbeef123", "ref": "improve-parser"},
                        "html_url": "https://github.com/octo/public-lib/pull/7",
                    }
                ],
            )
        if request.method == "GET" and path == "/repos/octo/public-lib/pulls/7/files":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "parser.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 0,
                        "patch": "@@ -1,1 +1,2 @@\n def parse(x):\n+    return x.strip()\n",
                    }
                ],
            )
        if request.method == "POST" and path == "/repos/octo/public-lib/pulls/7/comments":
            return httpx.Response(
                201,
                json={"html_url": "https://github.com/octo/public-lib/pull/7#discussion_r1"},
            )
        return httpx.Response(
            404, json={"message": f"Unhandled mock route: {request.method} {path}"}
        )

    # Avoid triggering real Gemini background review during this API test
    mock_settings = type(
        "S", (), {"auto_review_initial_prs": 0, "github_token": "tok"}
    )()
    monkeypatch.setattr("app.main.get_settings", lambda: mock_settings)

    mock_gh = GitHubClient(token="ghp_testtoken", transport=httpx.MockTransport(mock_handler))
    app.dependency_overrides[get_github_client] = lambda: mock_gh

    # 1. Add external repository
    create_resp = client.post("/api/repos", json={"repo_url": "https://github.com/octo/public-lib"})
    assert create_resp.status_code == 201
    repo_data = create_resp.json()
    assert repo_data["ownership_mode"] == "external_suggest_only"
    assert repo_data["can_apply_changes"] is False
    assert repo_data["open_pr_count"] == 1
    repo_id = repo_data["id"]

    # 2. Second sync returns 304 Not Modified
    sync_resp = client.post(f"/api/repos/{repo_id}/sync")
    assert sync_resp.status_code == 200
    assert sync_resp.json()["not_modified"] is True

    # 3. List PRs and fetch PR detail
    prs_resp = client.get(f"/api/repos/{repo_id}/prs")
    assert prs_resp.status_code == 200
    prs = prs_resp.json()
    assert len(prs) == 1
    pr_id = prs[0]["id"]

    detail_resp = client.get(f"/api/prs/{pr_id}")
    assert detail_resp.status_code == 200
    assert len(detail_resp.json()["files"]) == 1

    # 4. Seed a finding and test edit + post + 403 apply guardrail
    finding = ReviewFinding(
        pr_id=pr_id,
        file_path="parser.py",
        line_number=2,
        severity="warning",
        category="bug",
        title="Handle None input",
        explanation="x may be None before calling .strip().",
        original_code="    return x.strip()",
        suggested_code="    return x.strip() if x else ''",
        confidence=0.88,
        source_agent="bug",
    )
    session.add(finding)
    session.commit()
    session.refresh(finding)
    assert finding.id is not None

    patch_resp = client.patch(
        f"/api/findings/{finding.id}",
        json={"explanation": "Updated explanation: guard against None."},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["explanation"] == "Updated explanation: guard against None."

    post_resp = client.post(f"/api/findings/{finding.id}/post")
    assert post_resp.status_code == 200
    assert post_resp.json()["posted_to_github"] is True

    # External repo guardrail MUST return 403 Forbidden
    apply_resp = client.post(f"/api/findings/{finding.id}/apply")
    assert apply_resp.status_code == 403

    # 5. Delete repository
    del_resp = client.delete(f"/api/repos/{repo_id}")
    assert del_resp.status_code == 204
    assert client.get("/api/repos").json() == []


def test_apply_fix_allowed_on_owned_writable_repo(
    client: TestClient,
    session: Session,
) -> None:
    import base64

    encoded_original = base64.b64encode(b"def parse(x):\n    return x.strip()\n").decode("ascii")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and "/contents/parser.py" in request.url.path:
            return httpx.Response(200, json={"sha": "blobsha1", "content": encoded_original})
        if request.method == "PUT" and "/contents/parser.py" in request.url.path:
            return httpx.Response(
                200,
                json={"commit": {"sha": "commitsha999", "html_url": "https://github.com/me/myrepo/commit/commitsha999"}},
            )
        return httpx.Response(404)

    app.dependency_overrides[get_github_client] = lambda: GitHubClient(
        token="ghp_owner",
        transport=httpx.MockTransport(mock_handler),
    )

    repo = MonitoredRepo(
        owner="me",
        name="myrepo",
        repo_url="https://github.com/me/myrepo",
        ownership_mode="owned_writable",
        can_apply_changes=True,
    )
    session.add(repo)
    session.commit()
    session.refresh(repo)

    pr = PullRequest(
        repo_id=repo.id,  # type: ignore[arg-type]
        pr_number=3,
        title="Update parser",
        author="me",
        head_sha="abc999",
        head_ref="feat/parser",
        html_url="https://github.com/me/myrepo/pull/3",
    )
    session.add(pr)
    session.commit()
    session.refresh(pr)

    finding = ReviewFinding(
        pr_id=pr.id,  # type: ignore[arg-type]
        file_path="parser.py",
        line_number=2,
        severity="warning",
        category="bug",
        title="Guard None",
        explanation="Guard against None.",
        original_code="    return x.strip()",
        suggested_code="    return x.strip() if x else ''",
        confidence=0.9,
        source_agent="bug",
    )
    session.add(finding)
    session.commit()
    session.refresh(finding)

    resp = client.post(f"/api/findings/{finding.id}/apply")
    assert resp.status_code == 200
    assert resp.json()["applied"] is True
    assert resp.json()["commit_sha"] == "commitsha999"
