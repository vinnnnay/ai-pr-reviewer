"""Pydantic v2 schemas for LangGraph multi-agent PR review outputs."""

from typing import Literal

from pydantic import BaseModel, Field


class Finding(BaseModel):
    """A single code, security, or test finding anchored to a diff line."""

    file_path: str = Field(..., description="Relative file path exactly as shown in the diff")
    line_number: int = Field(..., ge=1, description="1-based line number from L<num> in the diff")
    severity: Literal["critical", "warning", "suggestion"] = "warning"
    category: Literal["bug", "security", "tests", "quality"] = "bug"
    title: str = Field(..., min_length=3, max_length=140)
    explanation: str = Field(..., min_length=10)
    original_code: str | None = Field(
        default=None,
        description="Exact original snippet from the diff to replace, if applicable",
    )
    suggested_code: str | None = Field(
        default=None,
        description="Drop-in replacement code snippet fixing the issue, if applicable",
    )
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    source_agent: Literal["bug", "security", "tests", "static"] = "bug"


class AgentFindings(BaseModel):
    """Structured output returned by each specialized Gemini reviewer."""

    findings: list[Finding] = Field(default_factory=list)


class CriticSynthesis(BaseModel):
    """Structured PR summary and overall risk level produced by the critic node."""

    summary: str = Field(
        ...,
        description="Concise 2-3 sentence summary of what this PR changes and key risks.",
    )
    risk_level: Literal["low", "medium", "high"] = "low"


class ReviewOutput(BaseModel):
    """Final validated review result persisted to the database."""

    summary: str
    risk_level: Literal["low", "medium", "high"]
    findings: list[Finding] = Field(default_factory=list)
    token_usage: dict[str, int] = Field(default_factory=dict)
