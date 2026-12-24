"""Async GitHub REST API client with ETag polling and ownership detection."""

import base64
import re
from urllib.parse import urlparse

import httpx

GITHUB_API_BASE = "https://api.github.com"


class GitHubAPIError(Exception):
    """Raised when GitHub REST API returns an error status."""

    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(f"GitHub API error ({status_code}): {message}")


def parse_github_repo_url(repo_url: str) -> tuple[str, str, str]:
    """
    Parse a GitHub repository URL or 'owner/repo' string.

    Returns (owner, name, canonical_url).
    """
    raw = repo_url.strip()
    if not raw:
        raise ValueError("Repository URL cannot be empty.")

    # Handle owner/repo shorthand
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", raw):
        owner, name = raw.split("/", 1)
        name = name.removesuffix(".git")
        return owner, name, f"https://github.com/{owner}/{name}"

    if raw.startswith("git@github.com:"):
        path_part = raw.removeprefix("git@github.com:").strip("/")
        parts = [p for p in path_part.split("/") if p]
        if len(parts) < 2:
            raise ValueError(f"Invalid GitHub repository URL: {repo_url}")
        owner, name = parts[0], parts[1].removesuffix(".git")
        return owner, name, f"https://github.com/{owner}/{name}"

    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = parsed.netloc.lower()
    if host not in {"github.com", "www.github.com"}:
        raise ValueError(f"Only github.com repository URLs are supported (got '{host}').")

    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"Invalid GitHub repository URL: {repo_url}")

    owner = parts[0]
    name = parts[1].removesuffix(".git")
    if not owner or not name:
        raise ValueError(f"Invalid GitHub repository URL: {repo_url}")

    return owner, name, f"https://github.com/{owner}/{name}"


class GitHubClient:
    """Async GitHub REST client supporting unauthenticated and token-authenticated calls."""

    def __init__(
        self,
        token: str = "",
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.token = token.strip()
        self.timeout = timeout
        self.transport = transport

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-pr-reviewer/0.1.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=GITHUB_API_BASE,
            timeout=self.timeout,
            transport=self.transport,
            follow_redirects=True,
        )

    @staticmethod
    def _raise_for_error(resp: httpx.Response) -> None:
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("message", resp.text)
            except Exception:
                detail = resp.text
            raise GitHubAPIError(resp.status_code, detail)

    async def get_repo(self, owner: str, name: str) -> dict:
        """Fetch repository metadata including permissions.push."""
        async with self._client() as client:
            resp = await client.get(f"/repos/{owner}/{name}", headers=self._headers())
            self._raise_for_error(resp)
            data = resp.json()

        permissions = data.get("permissions") or {}
        can_push = bool(permissions.get("push", False)) if self.token else False
        return {
            "owner": data.get("owner", {}).get("login", owner),
            "name": data.get("name", name),
            "html_url": data.get("html_url", f"https://github.com/{owner}/{name}"),
            "default_branch": data.get("default_branch", "main"),
            "can_apply_changes": can_push,
            "ownership_mode": "owned_writable" if can_push else "external_suggest_only",
        }

    async def list_open_pulls(
        self,
        owner: str,
        name: str,
        etag: str | None = None,
        per_page: int = 30,
    ) -> tuple[list[dict] | None, str | None, bool]:
        """
        Fetch open PRs with conditional ETag support.

        Returns (pulls_or_none, etag, not_modified).
        """
        extra = {"If-None-Match": etag} if etag else None
        async with self._client() as client:
            resp = await client.get(
                f"/repos/{owner}/{name}/pulls",
                params={
                    "state": "open",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": per_page,
                },
                headers=self._headers(extra),
            )
            if resp.status_code == 304:
                return None, etag, True
            self._raise_for_error(resp)
            new_etag = resp.headers.get("ETag") or etag
            return resp.json(), new_etag, False

    async def get_pull(self, owner: str, name: str, pr_number: int) -> dict:
        """Fetch full metadata for a single pull request."""
        async with self._client() as client:
            resp = await client.get(
                f"/repos/{owner}/{name}/pulls/{pr_number}",
                headers=self._headers(),
            )
            self._raise_for_error(resp)
            return resp.json()

    async def get_pull_files(self, owner: str, name: str, pr_number: int) -> list[dict]:
        """Fetch changed files and patches for a pull request."""
        files: list[dict] = []
        async with self._client() as client:
            page = 1
            while page <= 3:
                resp = await client.get(
                    f"/repos/{owner}/{name}/pulls/{pr_number}/files",
                    params={"per_page": 100, "page": page},
                    headers=self._headers(),
                )
                self._raise_for_error(resp)
                batch = resp.json()
                if not batch:
                    break
                files.extend(batch)
                if len(batch) < 100:
                    break
                page += 1
        return files

    async def post_review_comment(
        self,
        owner: str,
        name: str,
        pr_number: int,
        commit_id: str,
        path: str,
        line: int,
        body: str,
    ) -> dict:
        """
        Post an inline PR review comment (or fallback issue comment if line mapping fails).
        Requires GITHUB_TOKEN with PR write permission.
        """
        if not self.token:
            raise GitHubAPIError(401, "GITHUB_TOKEN is required to post comments to GitHub.")

        async with self._client() as client:
            inline_payload = {
                "body": body,
                "commit_id": commit_id,
                "path": path,
                "line": line,
                "side": "RIGHT",
            }
            resp = await client.post(
                f"/repos/{owner}/{name}/pulls/{pr_number}/comments",
                json=inline_payload,
                headers=self._headers(),
            )
            if resp.status_code == 422:
                # Fallback to PR conversation comment if commit/line is no longer in diff
                fallback_body = f"**`{path}` (Line {line})**\n\n{body}"
                fallback_resp = await client.post(
                    f"/repos/{owner}/{name}/issues/{pr_number}/comments",
                    json={"body": fallback_body},
                    headers=self._headers(),
                )
                self._raise_for_error(fallback_resp)
                data = fallback_resp.json()
                return {"html_url": data.get("html_url"), "mode": "issue_comment"}

            self._raise_for_error(resp)
            data = resp.json()
            return {"html_url": data.get("html_url"), "mode": "inline_review_comment"}

    async def apply_suggestion_to_branch(
        self,
        owner: str,
        name: str,
        branch: str,
        file_path: str,
        line_number: int,
        original_code: str | None,
        suggested_code: str,
        commit_message: str,
    ) -> dict:
        """
        Commit an approved code suggestion directly to an owned repo's PR branch.
        """
        if not self.token:
            raise GitHubAPIError(401, "GITHUB_TOKEN is required to commit fixes.")

        async with self._client() as client:
            get_resp = await client.get(
                f"/repos/{owner}/{name}/contents/{file_path}",
                params={"ref": branch},
                headers=self._headers(),
            )
            self._raise_for_error(get_resp)
            file_data = get_resp.json()
            raw_b64 = file_data.get("content", "")
            file_sha = file_data["sha"]
            content = base64.b64decode(raw_b64).decode("utf-8")

            updated_content = _apply_code_replacement(
                content=content,
                line_number=line_number,
                original_code=original_code,
                suggested_code=suggested_code,
            )
            encoded = base64.b64encode(updated_content.encode("utf-8")).decode("ascii")

            put_resp = await client.put(
                f"/repos/{owner}/{name}/contents/{file_path}",
                json={
                    "message": commit_message,
                    "content": encoded,
                    "sha": file_sha,
                    "branch": branch,
                },
                headers=self._headers(),
            )
            self._raise_for_error(put_resp)
            commit_info = put_resp.json().get("commit", {})
            return {
                "commit_sha": commit_info.get("sha"),
                "commit_url": commit_info.get("html_url"),
            }

    async def get_file_content(
        self,
        owner: str,
        name: str,
        path: str,
        ref: str,
        max_bytes: int = 24000,
    ) -> str | None:
        """
        Fetch a single file's UTF-8 content at a specific git ref/SHA.
        Returns None if the path does not exist, is a directory, or is binary.
        """
        clean_path = path.strip().lstrip("/")
        if not clean_path:
            return None
        async with self._client() as client:
            resp = await client.get(
                f"/repos/{owner}/{name}/contents/{clean_path}",
                params={"ref": ref} if ref else None,
                headers=self._headers(),
            )
            if resp.status_code in {403, 404}:
                return None
            self._raise_for_error(resp)
            data = resp.json()

        if not isinstance(data, dict) or data.get("type") != "file":
            return None

        raw_b64 = data.get("content") or ""
        if not raw_b64:
            return None
        try:
            decoded = base64.b64decode(raw_b64).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None

        if len(decoded) > max_bytes:
            return decoded[:max_bytes] + "\n... [file truncated]"
        return decoded

    async def list_repo_paths(
        self,
        owner: str,
        name: str,
        ref: str,
        max_entries: int = 2000,
    ) -> list[str]:
        """
        List repository file paths at a git ref/SHA using the recursive Git Trees API.
        Returns an empty list if the tree cannot be retrieved.
        """
        if not ref:
            return []
        async with self._client() as client:
            resp = await client.get(
                f"/repos/{owner}/{name}/git/trees/{ref}",
                params={"recursive": "1"},
                headers=self._headers(),
            )
            if resp.status_code in {403, 404, 409, 422}:
                return []
            self._raise_for_error(resp)
            data = resp.json()

        paths: list[str] = []
        for entry in data.get("tree", []):
            if entry.get("type") != "blob":
                continue
            path = entry.get("path", "")
            if not path:
                continue
            paths.append(path)
            if len(paths) >= max_entries:
                break
        return paths


def _apply_code_replacement(
    content: str,
    line_number: int,
    original_code: str | None,
    suggested_code: str,
) -> str:
    """Replace original_code or target line inside file content."""
    if original_code and original_code in content:
        return content.replace(original_code, suggested_code, 1)

    lines = content.splitlines(keepends=True)
    idx = max(0, min(len(lines) - 1, line_number - 1))
    if not lines:
        return suggested_code
    ending = "\n" if lines[idx].endswith("\n") else ""
    replacement_lines = suggested_code.rstrip("\n") + ending
    lines[idx] = replacement_lines
    return "".join(lines)
