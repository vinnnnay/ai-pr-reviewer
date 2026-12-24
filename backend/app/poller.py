"""Background PR sync, ETag polling, and review execution pipeline."""

import asyncio
import json
import logging

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.agent.graph import StructuredCallable, run_pr_review
from app.config import get_settings
from app.db import get_engine, session_scope
from app.diff_parser import parse_pr_files
from app.github_client import GitHubClient
from app.models import (
    DiffLineRead,
    MonitoredRepo,
    ParsedFilePatchRead,
    PullRequest,
    ReviewFinding,
    SyncResponse,
    utcnow,
)

logger = logging.getLogger(__name__)


def serialize_parsed_files(raw_files: list[dict]) -> str:
    """Parse raw GitHub file patches into JSON-serializable UI diff structures."""
    parsed = parse_pr_files(raw_files)
    payload = [
        ParsedFilePatchRead(
            filename=pf.filename,
            status=pf.status,
            additions=pf.additions,
            deletions=pf.deletions,
            patch=pf.patch,
            valid_lines=sorted(pf.valid_lines),
            lines=[
                DiffLineRead(
                    line_number=line.line_number,
                    old_line_number=line.old_line_number,
                    kind=line.kind,  # type: ignore[arg-type]
                    content=line.content,
                )
                for line in pf.lines
            ],
        ).model_dump()
        for pf in parsed
    ]
    return json.dumps(payload)


def deserialize_parsed_files(files_json: str | None) -> list[ParsedFilePatchRead]:
    """Load stored parsed diff patches from JSON."""
    if not files_json:
        return []
    try:
        items = json.loads(files_json)
        return [ParsedFilePatchRead.model_validate(item) for item in items]
    except Exception:
        return []


async def sync_repository_prs(
    session: Session,
    repo: MonitoredRepo,
    github_client: GitHubClient,
    queue_limit: int | None = None,
) -> tuple[SyncResponse, list[int]]:
    """
    Sync open PRs for a monitored repository using conditional ETag polling.

    Returns (SyncResponse, list of PR IDs queued for AI review).
    """
    assert repo.id is not None
    pulls, new_etag, not_modified = await github_client.list_open_pulls(
        repo.owner,
        repo.name,
        etag=repo.etag,
    )
    repo.last_synced_at = utcnow()

    if not_modified or pulls is None:
        session.add(repo)
        session.commit()
        session.refresh(repo)
        return (
            SyncResponse(
                repo_id=repo.id,
                not_modified=True,
                synced_prs=0,
                queued_reviews=0,
            ),
            [],
        )

    repo.etag = new_etag
    session.add(repo)

    existing_prs = session.exec(
        select(PullRequest).where(PullRequest.repo_id == repo.id)
    ).all()
    by_number = {pr.pr_number: pr for pr in existing_prs}
    open_numbers: set[int] = set()
    queued_pr_ids: list[int] = []

    for gh_pr in pulls:
        pr_number = int(gh_pr["number"])
        open_numbers.add(pr_number)
        head = gh_pr.get("head") or {}
        head_sha = head.get("sha", "")
        head_ref = head.get("ref", "")
        title = gh_pr.get("title", f"PR #{pr_number}")
        author = (gh_pr.get("user") or {}).get("login", "unknown")
        html_url = gh_pr.get("html_url", f"{repo.repo_url}/pull/{pr_number}")

        existing = by_number.get(pr_number)
        needs_review = False

        if existing is None:
            pr_obj = PullRequest(
                repo_id=repo.id,
                pr_number=pr_number,
                title=title,
                author=author,
                state="open",
                head_sha=head_sha,
                head_ref=head_ref,
                html_url=html_url,
                review_status="pending",
                updated_at=utcnow(),
            )
            session.add(pr_obj)
            session.flush()
            needs_review = True
        else:
            sha_changed = bool(head_sha and existing.head_sha != head_sha)
            existing.title = title
            existing.author = author
            existing.state = "open"
            existing.head_ref = head_ref or existing.head_ref
            existing.html_url = html_url
            if sha_changed:
                existing.head_sha = head_sha
                existing.review_status = "pending"
                needs_review = True
            elif existing.review_status == "pending":
                needs_review = True
            existing.updated_at = utcnow()
            session.add(existing)
            pr_obj = existing

        if needs_review and pr_obj.id is not None:
            if queue_limit is None or len(queued_pr_ids) < queue_limit:
                queued_pr_ids.append(pr_obj.id)

    # Mark previously open PRs missing from open list as closed
    for pr in existing_prs:
        if pr.pr_number not in open_numbers and pr.state == "open":
            pr.state = "closed"
            pr.updated_at = utcnow()
            session.add(pr)

    session.commit()

    return (
        SyncResponse(
            repo_id=repo.id,
            not_modified=False,
            synced_prs=len(pulls),
            queued_reviews=len(queued_pr_ids),
        ),
        queued_pr_ids,
    )


async def review_pull_request(
    pr_id: int,
    github_client: GitHubClient | None = None,
    engine: Engine | None = None,
    structured_runner: StructuredCallable | None = None,
) -> PullRequest | None:
    """Fetch PR diff from GitHub, run LangGraph + Gemini review, and persist findings."""
    settings = get_settings()
    gh = github_client or GitHubClient(token=settings.github_token)
    target_engine = engine or get_engine()

    with session_scope(target_engine) as session:
        pr = session.get(PullRequest, pr_id)
        if pr is None:
            return None
        repo = session.get(MonitoredRepo, pr.repo_id)
        if repo is None:
            return None

        pr.review_status = "reviewing"
        pr.updated_at = utcnow()
        session.add(pr)
        session.commit()

        owner, name = repo.owner, repo.name
        pr_number = pr.pr_number
        pr_title = pr.title
        pr_author = pr.author
        head_ref = pr.head_ref
        head_sha = pr.head_sha

    try:
        raw_files = await gh.get_pull_files(owner, name, pr_number)
        if not head_ref:
            try:
                gh_pr = await gh.get_pull(owner, name, pr_number)
                head_ref = (gh_pr.get("head") or {}).get("ref", "")
            except Exception:
                pass

        files_json = serialize_parsed_files(raw_files)
        review_output = await run_pr_review(
            pr_title=pr_title,
            pr_author=pr_author,
            raw_files=raw_files,
            repo_owner=owner,
            repo_name=name,
            head_sha=head_sha,
            github_client=gh,
            structured_runner=structured_runner,
        )

        with session_scope(target_engine) as session:
            pr = session.get(PullRequest, pr_id)
            if pr is None:
                return None

            old_findings = session.exec(
                select(ReviewFinding).where(ReviewFinding.pr_id == pr_id)
            ).all()
            for old in old_findings:
                session.delete(old)

            for item in review_output.findings:
                session.add(
                    ReviewFinding(
                        pr_id=pr_id,
                        file_path=item.file_path,
                        line_number=item.line_number,
                        severity=item.severity,
                        category=item.category,
                        title=item.title,
                        explanation=item.explanation,
                        original_code=item.original_code,
                        suggested_code=item.suggested_code,
                        confidence=item.confidence,
                        source_agent=item.source_agent,
                    )
                )

            pr.files_json = files_json
            pr.head_ref = head_ref or pr.head_ref
            pr.summary = review_output.summary
            pr.risk_level = review_output.risk_level
            pr.review_status = "completed"
            pr.updated_at = utcnow()
            session.add(pr)
            session.commit()
            session.refresh(pr)
            return pr

    except Exception as exc:
        logger.exception("PR review failed for pr_id=%s: %s", pr_id, exc)
        with session_scope(target_engine) as session:
            pr = session.get(PullRequest, pr_id)
            if pr is not None:
                pr.review_status = "failed"
                pr.summary = f"Review failed: {exc}"
                pr.updated_at = utcnow()
                session.add(pr)
                session.commit()
                session.refresh(pr)
                return pr
        return None


async def run_queued_reviews(
    pr_ids: list[int],
    github_client: GitHubClient | None = None,
    engine: Engine | None = None,
) -> None:
    """Execute queued PR reviews sequentially to respect API rate limits."""
    for pr_id in pr_ids:
        await review_pull_request(pr_id=pr_id, github_client=github_client, engine=engine)


async def poll_all_repositories() -> None:
    """Scheduled APScheduler job: ETag-poll all monitored repos and review changed PRs."""
    settings = get_settings()
    gh = GitHubClient(token=settings.github_token)
    engine = get_engine()

    queued_ids: list[int] = []
    with session_scope(engine) as session:
        repos = session.exec(select(MonitoredRepo)).all()
        for repo in repos:
            try:
                _, pr_ids = await sync_repository_prs(session, repo, gh)
                queued_ids.extend(pr_ids)
            except Exception as exc:
                logger.warning("Sync failed for %s/%s: %s", repo.owner, repo.name, exc)
            await asyncio.sleep(0.1)

    if queued_ids:
        await run_queued_reviews(queued_ids, github_client=gh, engine=engine)
