"""SQLModel database tables and Pydantic API schemas."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field as PydanticField
from sqlmodel import Field, Relationship, SQLModel


def utcnow() -> datetime:
    """Return timezone-aware UTC datetime for SQLModel UTCDateTime compatibility."""
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# Database Tables
# ---------------------------------------------------------------------------


class MonitoredRepo(SQLModel, table=True):
    """GitHub repository registered for continuous PR monitoring."""

    __tablename__ = "monitored_repos"

    id: int | None = Field(default=None, primary_key=True)
    owner: str = Field(index=True)
    name: str = Field(index=True)
    repo_url: str = Field(unique=True, index=True)
    default_branch: str = Field(default="main")
    ownership_mode: str = Field(default="external_suggest_only")
    can_apply_changes: bool = Field(default=False)
    etag: str | None = Field(default=None)
    last_synced_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)

    pull_requests: list["PullRequest"] = Relationship(
        back_populates="repo",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


class PullRequest(SQLModel, table=True):
    """Tracked GitHub Pull Request and its latest AI review state."""

    __tablename__ = "pull_requests"

    id: int | None = Field(default=None, primary_key=True)
    repo_id: int = Field(foreign_key="monitored_repos.id", index=True)
    pr_number: int = Field(index=True)
    title: str
    author: str
    state: str = Field(default="open")
    head_sha: str
    head_ref: str = Field(default="")
    html_url: str
    review_status: str = Field(default="pending")
    risk_level: str | None = Field(default=None)
    summary: str | None = Field(default=None)
    files_json: str | None = Field(default=None)
    updated_at: datetime = Field(default_factory=utcnow)

    repo: MonitoredRepo | None = Relationship(back_populates="pull_requests")
    findings: list["ReviewFinding"] = Relationship(
        back_populates="pull_request",
        sa_relationship_kwargs={"cascade": "all, delete-orphan"},
    )


class ReviewFinding(SQLModel, table=True):
    """Validated line-level review finding and optional fix suggestion."""

    __tablename__ = "review_findings"

    id: int | None = Field(default=None, primary_key=True)
    pr_id: int = Field(foreign_key="pull_requests.id", index=True)
    file_path: str
    line_number: int
    severity: str
    category: str
    title: str
    explanation: str
    original_code: str | None = Field(default=None)
    suggested_code: str | None = Field(default=None)
    confidence: float = Field(default=0.8)
    source_agent: str
    user_edited_body: str | None = Field(default=None)
    posted_to_github: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)

    pull_request: PullRequest | None = Relationship(back_populates="findings")


# ---------------------------------------------------------------------------
# API Request & Response Schemas
# ---------------------------------------------------------------------------


class RepoCreateRequest(BaseModel):
    """Request body for registering a GitHub repository."""

    repo_url: str = PydanticField(..., min_length=3, examples=["https://github.com/fastapi/fastapi"])


class RepoRead(BaseModel):
    """API response for a monitored repository."""

    id: int
    owner: str
    name: str
    repo_url: str
    default_branch: str
    ownership_mode: Literal["owned_writable", "external_suggest_only"] | str
    can_apply_changes: bool
    etag: str | None = None
    last_synced_at: datetime | None = None
    created_at: datetime
    open_pr_count: int = 0


class FindingRead(BaseModel):
    """API response for a single review finding."""

    id: int
    pr_id: int
    file_path: str
    line_number: int
    severity: str
    category: str
    title: str
    explanation: str
    original_code: str | None = None
    suggested_code: str | None = None
    confidence: float
    source_agent: str
    user_edited_body: str | None = None
    posted_to_github: bool
    created_at: datetime


class FindingUpdateRequest(BaseModel):
    """Partial update for human-in-the-loop editing of a finding."""

    explanation: str | None = None
    suggested_code: str | None = None
    user_edited_body: str | None = None


class DiffLineRead(BaseModel):
    """Single line inside a parsed diff hunk."""

    line_number: int | None = None
    old_line_number: int | None = None
    kind: Literal["context", "add", "remove", "hunk"]
    content: str


class ParsedFilePatchRead(BaseModel):
    """Parsed diff patch for a single changed file in a PR."""

    filename: str
    status: str
    additions: int = 0
    deletions: int = 0
    patch: str = ""
    valid_lines: list[int] = PydanticField(default_factory=list)
    lines: list[DiffLineRead] = PydanticField(default_factory=list)


class PullRequestRead(BaseModel):
    """API summary response for a Pull Request."""

    id: int
    repo_id: int
    pr_number: int
    title: str
    author: str
    state: str
    head_sha: str
    head_ref: str = ""
    html_url: str
    review_status: str
    risk_level: str | None = None
    summary: str | None = None
    updated_at: datetime
    finding_count: int = 0


class PullRequestDetail(PullRequestRead):
    """Detailed PR response including repo ownership info, diffs, and findings."""

    repo_owner: str
    repo_name: str
    repo_url: str
    ownership_mode: str
    can_apply_changes: bool
    files: list[ParsedFilePatchRead] = PydanticField(default_factory=list)
    findings: list[FindingRead] = PydanticField(default_factory=list)


class SyncResponse(BaseModel):
    """Result of an ETag-aware repository PR sync."""

    repo_id: int
    not_modified: bool
    synced_prs: int
    queued_reviews: int


class PostFindingResponse(BaseModel):
    """Result of posting a human-approved review comment to GitHub."""

    finding_id: int
    posted_to_github: bool
    comment_url: str | None = None
    mode: str


class ApplyFindingResponse(BaseModel):
    """Result of committing an owner-approved fix directly to the PR branch."""

    finding_id: int
    applied: bool
    commit_sha: str | None = None
    commit_url: str | None = None
