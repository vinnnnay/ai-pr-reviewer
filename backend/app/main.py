"""FastAPI application, API routes, ownership guardrails, and APScheduler lifecycle."""

import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Response, status
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import Session, select

from app.config import get_settings
from app.db import create_db_and_tables, get_session
from app.github_client import GitHubAPIError, GitHubClient, parse_github_repo_url
from app.models import (
    ApplyFindingResponse,
    FindingRead,
    FindingUpdateRequest,
    MonitoredRepo,
    PostFindingResponse,
    PullRequest,
    PullRequestDetail,
    PullRequestRead,
    RepoCreateRequest,
    RepoRead,
    ReviewFinding,
    SyncResponse,
)
from app.poller import (
    deserialize_parsed_files,
    poll_all_repositories,
    review_pull_request,
    run_queued_reviews,
    serialize_parsed_files,
    sync_repository_prs,
)

logger = logging.getLogger(__name__)


def get_github_client() -> GitHubClient:
    """FastAPI dependency returning a configured GitHubClient."""
    return GitHubClient(token=get_settings().github_token)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Create database tables and manage background APScheduler PR polling."""
    create_db_and_tables()
    settings = get_settings()
    scheduler: AsyncIOScheduler | None = None
    if settings.enable_scheduler:
        scheduler = AsyncIOScheduler()
        scheduler.add_job(
            poll_all_repositories,
            trigger="interval",
            seconds=max(30, settings.poll_interval_seconds),
            id="poll_github_prs",
            replace_existing=True,
        )
        scheduler.start()
        logger.info("APScheduler started (interval=%ss)", settings.poll_interval_seconds)

    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)


app = FastAPI(
    title="AI PR Monitor & Code Review Dashboard API",
    version="0.1.0",
    lifespan=lifespan,
)

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _to_repo_read(session: Session, repo: MonitoredRepo) -> RepoRead:
    assert repo.id is not None
    open_count = len(
        session.exec(
            select(PullRequest).where(
                PullRequest.repo_id == repo.id,
                PullRequest.state == "open",
            )
        ).all()
    )
    return RepoRead(
        id=repo.id,
        owner=repo.owner,
        name=repo.name,
        repo_url=repo.repo_url,
        default_branch=repo.default_branch,
        ownership_mode=repo.ownership_mode,
        can_apply_changes=repo.can_apply_changes,
        etag=repo.etag,
        last_synced_at=repo.last_synced_at,
        created_at=repo.created_at,
        open_pr_count=open_count,
    )


def _to_pr_read(session: Session, pr: PullRequest) -> PullRequestRead:
    assert pr.id is not None
    finding_count = len(
        session.exec(select(ReviewFinding).where(ReviewFinding.pr_id == pr.id)).all()
    )
    return PullRequestRead(
        id=pr.id,
        repo_id=pr.repo_id,
        pr_number=pr.pr_number,
        title=pr.title,
        author=pr.author,
        state=pr.state,
        head_sha=pr.head_sha,
        head_ref=pr.head_ref,
        html_url=pr.html_url,
        review_status=pr.review_status,
        risk_level=pr.risk_level,
        summary=pr.summary,
        updated_at=pr.updated_at,
        finding_count=finding_count,
    )


def _to_finding_read(finding: ReviewFinding) -> FindingRead:
    assert finding.id is not None
    return FindingRead(
        id=finding.id,
        pr_id=finding.pr_id,
        file_path=finding.file_path,
        line_number=finding.line_number,
        severity=finding.severity,
        category=finding.category,
        title=finding.title,
        explanation=finding.explanation,
        original_code=finding.original_code,
        suggested_code=finding.suggested_code,
        confidence=finding.confidence,
        source_agent=finding.source_agent,
        user_edited_body=finding.user_edited_body,
        posted_to_github=finding.posted_to_github,
        created_at=finding.created_at,
    )


def _format_github_comment(finding: ReviewFinding) -> str:
    """Format a finding into a GitHub Markdown comment with optional ```suggestion block."""
    if finding.user_edited_body and finding.user_edited_body.strip():
        return finding.user_edited_body.strip()

    parts = [
        f"**[{finding.severity.upper()} | {finding.category}] {finding.title}**",
        "",
        finding.explanation,
    ]
    if finding.suggested_code is not None and finding.suggested_code.strip():
        parts.extend(
            [
                "",
                "```suggestion",
                finding.suggested_code.rstrip("\n"),
                "```",
            ]
        )
    parts.append(
        f"\n<sub>Generated by AI PR Monitor ({finding.source_agent} agent, "
        f"confidence {finding.confidence:.2f})</sub>"
    )
    return "\n".join(parts)


@app.get("/health")
def health_check() -> dict[str, str]:
    """Liveness endpoint."""
    return {"status": "ok"}


@app.post("/api/repos", response_model=RepoRead, status_code=status.HTTP_201_CREATED)
async def add_repository(
    payload: RepoCreateRequest,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> RepoRead:
    """Register a public GitHub repo, detect ownership mode, sync PRs, and queue initial reviews."""
    try:
        owner, name, canonical_url = parse_github_repo_url(payload.repo_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    existing = session.exec(
        select(MonitoredRepo).where(MonitoredRepo.repo_url == canonical_url)
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="Repository is already monitored.")

    try:
        meta = await gh.get_repo(owner, name)
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    repo = MonitoredRepo(
        owner=meta["owner"],
        name=meta["name"],
        repo_url=meta["html_url"],
        default_branch=meta["default_branch"],
        ownership_mode=meta["ownership_mode"],
        can_apply_changes=meta["can_apply_changes"],
    )
    session.add(repo)
    session.commit()
    session.refresh(repo)

    initial_limit = max(0, get_settings().auto_review_initial_prs)
    _, queued_ids = await sync_repository_prs(session, repo, gh, queue_limit=initial_limit)
    if queued_ids:
        background_tasks.add_task(run_queued_reviews, queued_ids, gh)

    session.refresh(repo)
    return _to_repo_read(session, repo)


@app.get("/api/repos", response_model=list[RepoRead])
def list_repositories(session: Session = Depends(get_session)) -> list[RepoRead]:
    """List all monitored GitHub repositories."""
    repos = session.exec(select(MonitoredRepo).order_by(MonitoredRepo.created_at.desc())).all()
    return [_to_repo_read(session, repo) for repo in repos]


@app.delete("/api/repos/{repo_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_repository(repo_id: int, session: Session = Depends(get_session)) -> Response:
    """Stop monitoring a repository and delete its stored PRs and findings."""
    repo = session.get(MonitoredRepo, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")
    session.delete(repo)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/repos/{repo_id}/sync", response_model=SyncResponse)
async def sync_repository(
    repo_id: int,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> SyncResponse:
    """Manually trigger an ETag-aware PR sync for a repository."""
    repo = session.get(MonitoredRepo, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")

    try:
        sync_result, queued_ids = await sync_repository_prs(session, repo, gh)
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if queued_ids:
        background_tasks.add_task(run_queued_reviews, queued_ids, gh)

    return sync_result


@app.get("/api/repos/{repo_id}/prs", response_model=list[PullRequestRead])
def list_repository_prs(
    repo_id: int,
    session: Session = Depends(get_session),
) -> list[PullRequestRead]:
    """List PRs for a monitored repository."""
    repo = session.get(MonitoredRepo, repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")

    prs = session.exec(
        select(PullRequest)
        .where(PullRequest.repo_id == repo_id)
        .order_by(PullRequest.updated_at.desc())
    ).all()
    return [_to_pr_read(session, pr) for pr in prs]


@app.get("/api/prs/{pr_id}", response_model=PullRequestDetail)
async def get_pull_request_detail(
    pr_id: int,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> PullRequestDetail:
    """Get PR metadata, ownership mode, summary, diff patches, and ordered findings."""
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        raise HTTPException(status_code=404, detail="Pull Request not found.")
    repo = session.get(MonitoredRepo, pr.repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Parent repository not found.")

    if not pr.files_json:
        try:
            raw_files = await gh.get_pull_files(repo.owner, repo.name, pr.pr_number)
            pr.files_json = serialize_parsed_files(raw_files)
            session.add(pr)
            session.commit()
            session.refresh(pr)
        except Exception as exc:
            logger.warning("Could not fetch files for PR %s: %s", pr.id, exc)

    findings = session.exec(
        select(ReviewFinding)
        .where(ReviewFinding.pr_id == pr_id)
        .order_by(ReviewFinding.file_path, ReviewFinding.line_number)
    ).all()

    return PullRequestDetail(
        id=pr.id,  # type: ignore[arg-type]
        repo_id=pr.repo_id,
        pr_number=pr.pr_number,
        title=pr.title,
        author=pr.author,
        state=pr.state,
        head_sha=pr.head_sha,
        head_ref=pr.head_ref,
        html_url=pr.html_url,
        review_status=pr.review_status,
        risk_level=pr.risk_level,
        summary=pr.summary,
        updated_at=pr.updated_at,
        finding_count=len(findings),
        repo_owner=repo.owner,
        repo_name=repo.name,
        repo_url=repo.repo_url,
        ownership_mode=repo.ownership_mode,
        can_apply_changes=repo.can_apply_changes,
        files=deserialize_parsed_files(pr.files_json),
        findings=[_to_finding_read(f) for f in findings],
    )


@app.post("/api/prs/{pr_id}/review", response_model=PullRequestRead)
async def trigger_pr_review(
    pr_id: int,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> PullRequestRead:
    """Manually trigger or re-run the Gemini LangGraph review for a PR."""
    pr = session.get(PullRequest, pr_id)
    if pr is None:
        raise HTTPException(status_code=404, detail="Pull Request not found.")

    pr.review_status = "pending"
    session.add(pr)
    session.commit()
    session.refresh(pr)

    background_tasks.add_task(review_pull_request, pr_id, gh)
    return _to_pr_read(session, pr)


@app.patch("/api/findings/{finding_id}", response_model=FindingRead)
def update_finding(
    finding_id: int,
    payload: FindingUpdateRequest,
    session: Session = Depends(get_session),
) -> FindingRead:
    """Save human edits to a finding's explanation, suggested_code, or comment body."""
    finding = session.get(ReviewFinding, finding_id)
    if finding is None:
        raise HTTPException(status_code=404, detail="Finding not found.")

    if payload.explanation is not None:
        finding.explanation = payload.explanation
    if payload.suggested_code is not None:
        finding.suggested_code = payload.suggested_code
    if payload.user_edited_body is not None:
        finding.user_edited_body = payload.user_edited_body

    session.add(finding)
    session.commit()
    session.refresh(finding)
    return _to_finding_read(finding)


@app.post("/api/findings/{finding_id}/post", response_model=PostFindingResponse)
async def post_finding_to_github(
    finding_id: int,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> PostFindingResponse:
    """(HITL) Post a formatted review comment/suggestion to GitHub."""
    finding = session.get(ReviewFinding, finding_id)
    if finding is None:
        raise HTTPException(status_code=404, detail="Finding not found.")
    pr = session.get(PullRequest, finding.pr_id)
    if pr is None:
        raise HTTPException(status_code=404, detail="Pull Request not found.")
    repo = session.get(MonitoredRepo, pr.repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")

    body = _format_github_comment(finding)
    try:
        result = await gh.post_review_comment(
            owner=repo.owner,
            name=repo.name,
            pr_number=pr.pr_number,
            commit_id=pr.head_sha,
            path=finding.file_path,
            line=finding.line_number,
            body=body,
        )
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    finding.posted_to_github = True
    session.add(finding)
    session.commit()

    return PostFindingResponse(
        finding_id=finding_id,
        posted_to_github=True,
        comment_url=result.get("html_url"),
        mode=result.get("mode", "inline_review_comment"),
    )


@app.post("/api/findings/{finding_id}/apply", response_model=ApplyFindingResponse)
async def apply_finding_to_branch(
    finding_id: int,
    session: Session = Depends(get_session),
    gh: GitHubClient = Depends(get_github_client),
) -> ApplyFindingResponse:
    """
    (Owner-Only Guardrail) Commit an approved fix directly to the PR branch.
    Returns 403 Forbidden if repo.can_apply_changes is False (external_suggest_only).
    """
    finding = session.get(ReviewFinding, finding_id)
    if finding is None:
        raise HTTPException(status_code=404, detail="Finding not found.")
    pr = session.get(PullRequest, finding.pr_id)
    if pr is None:
        raise HTTPException(status_code=404, detail="Pull Request not found.")
    repo = session.get(MonitoredRepo, pr.repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found.")

    if not repo.can_apply_changes or repo.ownership_mode != "owned_writable":
        raise HTTPException(
            status_code=403,
            detail=(
                "Direct code changes are disabled for external repositories "
                "(external_suggest_only). Copy or post the suggestion instead."
            ),
        )

    if not finding.suggested_code or not finding.suggested_code.strip():
        raise HTTPException(
            status_code=400,
            detail="This finding does not have a suggested_code patch to apply.",
        )

    branch = pr.head_ref
    if not branch:
        try:
            gh_pr = await gh.get_pull(repo.owner, repo.name, pr.pr_number)
            branch = (gh_pr.get("head") or {}).get("ref", "")
        except GitHubAPIError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    if not branch:
        raise HTTPException(status_code=400, detail="Could not resolve PR head branch name.")

    try:
        commit_res = await gh.apply_suggestion_to_branch(
            owner=repo.owner,
            name=repo.name,
            branch=branch,
            file_path=finding.file_path,
            line_number=finding.line_number,
            original_code=finding.original_code,
            suggested_code=finding.suggested_code,
            commit_message=f"fix(ai-review): {finding.title} (#{pr.pr_number})",
        )
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    finding.posted_to_github = True
    session.add(finding)
    session.commit()

    return ApplyFindingResponse(
        finding_id=finding_id,
        applied=True,
        commit_sha=commit_res.get("commit_sha"),
        commit_url=commit_res.get("commit_url"),
    )
