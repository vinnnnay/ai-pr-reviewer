"""Unit tests for LangGraph critic validation, deduplication, and mocked Gemini pipeline."""

import pytest

from app.agent.graph import filter_and_deduplicate_findings, run_pr_review
from app.agent.schemas import AgentFindings, CriticSynthesis, Finding


def test_critic_filter_drops_invalid_lines_and_low_confidence() -> None:
    valid_lines_by_file = {"app/db.py": {12, 13, 14}}
    candidates = [
        Finding(
            file_path="app/db.py",
            line_number=999,  # Not in diff hunk
            severity="critical",
            category="security",
            title="Hallucinated line",
            explanation="This line does not exist in the diff hunk.",
            confidence=0.95,
            source_agent="security",
        ),
        Finding(
            file_path="nonexistent.py",
            line_number=1,
            severity="warning",
            category="bug",
            title="Hallucinated file",
            explanation="This file is not in the PR diff.",
            confidence=0.95,
            source_agent="bug",
        ),
        Finding(
            file_path="app/db.py",
            line_number=12,
            severity="suggestion",
            category="quality",
            title="Low confidence nitpick",
            explanation="Minor naming suggestion below threshold.",
            confidence=0.45,
            source_agent="tests",
        ),
        Finding(
            file_path="app/db.py",
            line_number=13,
            severity="warning",
            category="bug",
            title="Possible None dereference",
            explanation="user may be None before accessing user.id.",
            confidence=0.82,
            source_agent="bug",
        ),
        Finding(
            file_path="app/db.py",
            line_number=13,
            severity="critical",
            category="security",
            title="SQL injection on query",
            explanation="User-controlled string interpolated directly into SQL.",
            suggested_code='cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))',
            confidence=0.91,
            source_agent="security",
        ),
    ]

    result = filter_and_deduplicate_findings(
        candidates=candidates,
        valid_lines_by_file=valid_lines_by_file,
        min_confidence=0.75,
    )

    assert len(result) == 1
    assert result[0].line_number == 13
    assert result[0].severity == "critical"
    assert result[0].source_agent == "security"


@pytest.mark.asyncio
async def test_run_pr_review_with_mocked_gemini() -> None:
    raw_files = [
        {
            "filename": "app/query.py",
            "status": "modified",
            "additions": 3,
            "deletions": 0,
            "patch": (
                "@@ -1,1 +1,4 @@\n"
                " def fetch_user(cursor, user_id):\n"
                '+    sql = f"SELECT * FROM users WHERE id = {user_id}"\n'
                "+    cursor.execute(sql)\n"
                "+    return cursor.fetchone()\n"
            ),
        }
    ]

    async def mock_structured_runner(system_prompt: str, user_prompt: str, schema: type):
        if schema is CriticSynthesis:
            return (
                CriticSynthesis(
                    summary="Adds fetch_user helper with a critical SQL injection risk.",
                    risk_level="high",
                ),
                {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
            )
        if "Security Reviewer" in system_prompt:
            return (
                AgentFindings(
                    findings=[
                        Finding(
                            file_path="app/query.py",
                            line_number=2,
                            severity="critical",
                            category="security",
                            title="SQL injection via f-string",
                            explanation=(
                                "Interpolating user_id directly into SQL enables SQL injection."
                            ),
                            original_code=(
                                '    sql = f"SELECT * FROM users WHERE id = {user_id}"\n'
                                "    cursor.execute(sql)"
                            ),
                            suggested_code=(
                                '    cursor.execute("SELECT * FROM users WHERE id = %s", '
                                "(user_id,))"
                            ),
                            confidence=0.95,
                            source_agent="security",
                        )
                    ]
                ),
                {"input_tokens": 200, "output_tokens": 80, "total_tokens": 280},
            )
        return (
            AgentFindings(findings=[]),
            {"input_tokens": 150, "output_tokens": 10, "total_tokens": 160},
        )

    output = await run_pr_review(
        pr_title="Add user lookup helper",
        pr_author="octocat",
        raw_files=raw_files,
        min_confidence=0.75,
        structured_runner=mock_structured_runner,
    )

    assert output.risk_level == "high"
    assert "SQL injection" in output.summary
    assert len(output.findings) == 1
    assert output.findings[0].file_path == "app/query.py"
    assert output.findings[0].line_number == 2
    assert output.token_usage["total_tokens"] == 750
