"""LangGraph multi-agent PR review workflow powered by Google Gemini."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, tool
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph

from app.agent.prompts import (
    BUG_REVIEWER_PROMPT,
    CRITIC_SYNTHESIS_PROMPT,
    SECURITY_REVIEWER_PROMPT,
    TEST_REVIEWER_PROMPT,
)
from app.agent.schemas import AgentFindings, CriticSynthesis, Finding, ReviewOutput
from app.config import get_settings
from app.diff_parser import (
    ParsedFilePatch,
    extract_cross_file_targets,
    format_cross_file_context,
    format_diff_for_llm,
    parse_pr_files,
)
from app.github_client import GitHubClient
from app.static_tools import run_static_checks

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"critical": 3, "warning": 2, "suggestion": 1}

StructuredCallable = Callable[[str, str, type[Any]], Awaitable[tuple[Any, dict[str, int]]]]


class ReviewState(TypedDict, total=False):
    """State passed across LangGraph nodes during a PR review."""

    pr_title: str
    pr_author: str
    repo_owner: str
    repo_name: str
    head_sha: str
    raw_files: list[dict]
    parsed_files: list[ParsedFilePatch]
    valid_lines_by_file: dict[str, set[int]]
    diff_text: str
    repo_paths: list[str]
    cross_file_context: str
    static_findings: list[Finding]
    bug_findings: list[Finding]
    security_findings: list[Finding]
    test_findings: list[Finding]
    bug_tokens: dict[str, int]
    security_tokens: dict[str, int]
    test_tokens: dict[str, int]
    validated_findings: list[Finding]
    summary: str
    risk_level: Literal["low", "medium", "high"]
    min_confidence: float
    total_tokens: dict[str, int]


def filter_and_deduplicate_findings(
    candidates: list[Finding],
    valid_lines_by_file: dict[str, set[int]],
    min_confidence: float = 0.75,
) -> list[Finding]:
    """
    Validate findings against diff hunk line numbers, filter low-confidence noise,
    and deduplicate findings targeting the same (file_path, line_number).
    """
    best_by_location: dict[tuple[str, int], Finding] = {}

    for finding in candidates:
        valid_lines = valid_lines_by_file.get(finding.file_path)
        if not valid_lines or finding.line_number not in valid_lines:
            continue
        if finding.confidence < min_confidence:
            continue

        key = (finding.file_path, finding.line_number)
        existing = best_by_location.get(key)
        if existing is None:
            best_by_location[key] = finding
            continue

        new_score = (
            SEVERITY_RANK.get(finding.severity, 0),
            1 if finding.suggested_code else 0,
            finding.confidence,
        )
        old_score = (
            SEVERITY_RANK.get(existing.severity, 0),
            1 if existing.suggested_code else 0,
            existing.confidence,
        )
        if new_score > old_score:
            best_by_location[key] = finding

    return sorted(
        best_by_location.values(),
        key=lambda f: (-SEVERITY_RANK.get(f.severity, 0), f.file_path, f.line_number),
    )


def determine_fallback_risk_level(findings: list[Finding]) -> Literal["low", "medium", "high"]:
    """Deterministic risk level fallback derived from validated findings."""
    if any(f.severity == "critical" for f in findings):
        return "high"
    if any(f.severity == "warning" for f in findings):
        return "medium"
    return "low"


def _extract_token_usage(raw_msg: Any) -> dict[str, int]:
    """Extract token counts from LangChain AIMessage metadata when available."""
    usage = getattr(raw_msg, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return {}
    return {
        "input_tokens": int(usage.get("input_tokens", 0) or 0),
        "output_tokens": int(usage.get("output_tokens", 0) or 0),
        "total_tokens": int(usage.get("total_tokens", 0) or 0),
    }


def _merge_token_usage(*usages: dict[str, int]) -> dict[str, int]:
    """Sum token usage dicts across nodes."""
    merged = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for u in usages:
        if not u:
            continue
        merged["input_tokens"] += int(u.get("input_tokens", 0))
        merged["output_tokens"] += int(u.get("output_tokens", 0))
        merged["total_tokens"] += int(u.get("total_tokens", 0))
    return merged


def create_repo_context_tools(
    github_client: GitHubClient,
    owner: str,
    name: str,
    head_sha: str,
    repo_paths: list[str],
    initial_cache: dict[str, str] | None = None,
    max_live_reads: int = 6,
) -> list[BaseTool]:
    """Create bounded, cached LangChain tools for on-demand cross-file reads."""
    cache: dict[str, str] = dict(initial_cache or {})
    read_counter = {"count": 0}

    @tool
    async def read_repo_file(path: str) -> str:
        """Read a UTF-8 file from the GitHub repository at the PR head commit."""
        clean = path.strip().lstrip("./")
        if clean in cache:
            return cache[clean]
        if read_counter["count"] >= max_live_reads:
            return f"Read limit ({max_live_reads}) reached for this review."
        read_counter["count"] += 1
        content = await github_client.get_file_content(owner, name, clean, head_sha)
        if content is None:
            return f"File '{clean}' not found or unreadable at ref {head_sha[:7]}."
        cache[clean] = content
        return content

    @tool
    def list_repo_files(prefix: str = "") -> str:
        """List repository file paths matching an optional directory/path prefix."""
        clean_prefix = prefix.strip().lstrip("./")
        matches = [p for p in repo_paths if not clean_prefix or p.startswith(clean_prefix)]
        if not matches:
            return f"No tracked files found matching prefix '{clean_prefix}'."
        return "\n".join(matches[:80])

    return [read_repo_file, list_repo_files]


def _build_gemini_runner(
    model_name: str,
    api_key: str,
    tools_provider: Callable[[], list[BaseTool]] | None = None,
) -> StructuredCallable:
    """Create an async structured-output caller backed by Google Gemini."""
    llm = ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=api_key,
    )

    async def _invoke(
        system_prompt: str,
        user_prompt: str,
        schema: type[Any],
    ) -> tuple[Any, dict[str, int]]:
        messages: list[BaseMessage] = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]
        tool_tokens = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}

        tools = tools_provider() if (tools_provider and schema is AgentFindings) else []
        if tools:
            try:
                tool_map = {t.name: t for t in tools}
                tool_llm = llm.bind_tools(tools)
                for _ in range(2):
                    ai_msg = await tool_llm.ainvoke(messages)
                    tool_tokens = _merge_token_usage(tool_tokens, _extract_token_usage(ai_msg))
                    tool_calls = getattr(ai_msg, "tool_calls", None) or []
                    if not tool_calls:
                        break
                    messages.append(ai_msg)
                    for call in tool_calls[:4]:
                        t_name = call.get("name", "")
                        t_args = call.get("args") or {}
                        t_id = call.get("id") or t_name
                        selected = tool_map.get(t_name)
                        if selected is None:
                            output = f"Unknown tool: {t_name}"
                        else:
                            try:
                                output = str(await selected.ainvoke(t_args))
                            except Exception as exc:
                                output = f"Tool error: {exc}"
                        messages.append(ToolMessage(content=output, tool_call_id=t_id))
            except Exception as exc:
                logger.warning("Tool-calling step failed, falling back to direct review: %s", exc)
                messages = [
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=user_prompt),
                ]

        if any(isinstance(m, ToolMessage) for m in messages):
            messages.append(
                HumanMessage(
                    content=(
                        "Now return your final structured AgentFindings JSON based on the "
                        "Numbered Diff and the repository files you read."
                    )
                )
            )

        structured_llm = llm.with_structured_output(schema, include_raw=True)
        result = await structured_llm.ainvoke(messages)
        if isinstance(result, dict) and "parsed" in result:
            parsed = result["parsed"]
            tokens = _merge_token_usage(tool_tokens, _extract_token_usage(result.get("raw")))
            return parsed, tokens
        return result, tool_tokens

    return _invoke


def build_review_graph(
    structured_runner: StructuredCallable | None = None,
    github_client: GitHubClient | None = None,
):
    """Compile the LangGraph PR review pipeline."""
    settings = get_settings()
    runtime_context: dict[str, Any] = {
        "owner": "",
        "name": "",
        "head_sha": "",
        "repo_paths": [],
        "prefetched": {},
    }

    def _tools_for_runtime() -> list[BaseTool]:
        if (
            github_client is None
            or runtime_context["prefetched"]
            or not runtime_context["owner"]
            or not runtime_context["name"]
            or not runtime_context["head_sha"]
        ):
            return []
        return create_repo_context_tools(
            github_client=github_client,
            owner=runtime_context["owner"],
            name=runtime_context["name"],
            head_sha=runtime_context["head_sha"],
            repo_paths=runtime_context["repo_paths"],
            initial_cache=runtime_context["prefetched"],
        )

    runner = structured_runner
    if runner is None and settings.gemini_api_key:
        runner = _build_gemini_runner(
            settings.gemini_model,
            settings.gemini_api_key,
            tools_provider=_tools_for_runtime if github_client is not None else None,
        )

    async def prepare_diff(state: ReviewState) -> dict[str, Any]:
        raw_files = state.get("raw_files", [])
        parsed_files = parse_pr_files(raw_files)
        valid_lines_by_file = {pf.filename: pf.valid_lines for pf in parsed_files}
        diff_text = format_diff_for_llm(parsed_files)
        static_findings = run_static_checks(parsed_files)

        repo_paths: list[str] = []
        prefetched: dict[str, str] = {}
        owner = state.get("repo_owner", "")
        name = state.get("repo_name", "")
        head_sha = state.get("head_sha", "")

        if github_client is not None and owner and name and head_sha:
            try:
                repo_paths = await github_client.list_repo_paths(owner, name, head_sha)
                targets = extract_cross_file_targets(
                    parsed_files=parsed_files,
                    repo_paths=repo_paths,
                    max_targets=5,
                )
                if targets:
                    contents = await asyncio.gather(
                        *[
                            github_client.get_file_content(owner, name, path, head_sha)
                            for path in targets
                        ],
                        return_exceptions=True,
                    )
                    for path, content in zip(targets, contents, strict=True):
                        if isinstance(content, str) and content:
                            prefetched[path] = content
                    logger.info("Cross-file context prefetched: %s", list(prefetched.keys()))
            except Exception as exc:
                logger.warning("Cross-file context fetch skipped: %s", exc)

        runtime_context.update(
            {
                "owner": owner,
                "name": name,
                "head_sha": head_sha,
                "repo_paths": repo_paths,
                "prefetched": prefetched,
            }
        )

        return {
            "parsed_files": parsed_files,
            "valid_lines_by_file": valid_lines_by_file,
            "diff_text": diff_text,
            "repo_paths": repo_paths,
            "cross_file_context": format_cross_file_context(prefetched),
            "static_findings": static_findings,
        }

    async def _run_reviewer(
        state: ReviewState,
        system_prompt: str,
        agent_name: Literal["bug", "security", "tests"],
        extra_context: str = "",
    ) -> tuple[list[Finding], dict[str, int]]:
        diff_text = state.get("diff_text", "")
        if not diff_text.strip() or runner is None:
            return [], {}

        cross_ctx = state.get("cross_file_context", "")
        cross_section = f"\nRelated Repo Context (Read-Only):\n{cross_ctx}\n" if cross_ctx else ""

        user_prompt = (
            f"PR Title: {state.get('pr_title', '')}\n"
            f"PR Author: {state.get('pr_author', '')}\n"
            f"{extra_context}"
            f"{cross_section}\n"
            f"Numbered Diff:\n{diff_text}"
        )
        try:
            parsed, tokens = await runner(system_prompt, user_prompt, AgentFindings)
            findings: list[Finding] = []
            for f in getattr(parsed, "findings", []) or []:
                findings.append(f.model_copy(update={"source_agent": agent_name}))
            return findings, tokens
        except Exception as exc:
            logger.error("Reviewer %s failed: %s", agent_name, exc)
            return [], {}

    async def bug_reviewer(state: ReviewState) -> dict[str, Any]:
        findings, tokens = await _run_reviewer(state, BUG_REVIEWER_PROMPT, "bug")
        return {"bug_findings": findings, "bug_tokens": tokens}

    async def security_reviewer(state: ReviewState) -> dict[str, Any]:
        static_sec = [f for f in state.get("static_findings", []) if f.category == "security"]
        hints = ""
        if static_sec:
            lines = [f"- {f.file_path}:L{f.line_number} {f.title}" for f in static_sec]
            hints = "Bandit static hints detected:\n" + "\n".join(lines) + "\n"
        findings, tokens = await _run_reviewer(state, SECURITY_REVIEWER_PROMPT, "security", hints)
        return {"security_findings": findings, "security_tokens": tokens}

    async def test_reviewer(state: ReviewState) -> dict[str, Any]:
        repo_paths = state.get("repo_paths", [])
        test_hint = ""
        if repo_paths:
            test_files = [
                p for p in repo_paths if "test" in p.lower() or "spec" in p.lower()
            ][:25]
            if test_files:
                test_hint = "Existing test files in repository:\n" + "\n".join(test_files) + "\n"
        findings, tokens = await _run_reviewer(state, TEST_REVIEWER_PROMPT, "tests", test_hint)
        return {"test_findings": findings, "test_tokens": tokens}

    async def critic_filter(state: ReviewState) -> dict[str, Any]:
        min_conf = state.get("min_confidence", settings.min_finding_confidence)
        all_candidates = [
            *state.get("static_findings", []),
            *state.get("bug_findings", []),
            *state.get("security_findings", []),
            *state.get("test_findings", []),
        ]
        validated = filter_and_deduplicate_findings(
            candidates=all_candidates,
            valid_lines_by_file=state.get("valid_lines_by_file", {}),
            min_confidence=min_conf,
        )

        fallback_risk = determine_fallback_risk_level(validated)
        parsed_files = state.get("parsed_files", [])
        file_names = ", ".join(pf.filename for pf in parsed_files[:5]) or "changed files"
        fallback_summary = (
            f"Reviewed {len(parsed_files)} changed file(s) ({file_names}) in "
            f"'{state.get('pr_title', '')}'. "
            f"Identified {len(validated)} validated finding(s) with overall {fallback_risk} risk."
        )

        critic_tokens: dict[str, int] = {}
        summary = fallback_summary
        risk_level: Literal["low", "medium", "high"] = fallback_risk

        if runner is not None and parsed_files:
            findings_digest = (
                "\n".join(
                    f"- [{f.severity.upper()}] {f.file_path}:L{f.line_number} "
                    f"({f.category}): {f.title}"
                    for f in validated
                )
                or "No validated issues found."
            )
            critic_prompt = (
                f"PR Title: {state.get('pr_title', '')}\n"
                f"Changed files ({len(parsed_files)}): {file_names}\n\n"
                f"Validated Findings:\n{findings_digest}"
            )
            try:
                synthesis, critic_tokens = await runner(
                    CRITIC_SYNTHESIS_PROMPT,
                    critic_prompt,
                    CriticSynthesis,
                )
                if getattr(synthesis, "summary", None):
                    summary = synthesis.summary
                if getattr(synthesis, "risk_level", None) in {"low", "medium", "high"}:
                    risk_level = synthesis.risk_level
            except Exception as exc:
                logger.warning("Critic synthesis failed, using deterministic fallback: %s", exc)

        total_tokens = _merge_token_usage(
            state.get("bug_tokens", {}),
            state.get("security_tokens", {}),
            state.get("test_tokens", {}),
            critic_tokens,
        )
        return {
            "validated_findings": validated,
            "summary": summary,
            "risk_level": risk_level,
            "total_tokens": total_tokens,
        }

    graph = StateGraph(ReviewState)
    graph.add_node("prepare_diff", prepare_diff)
    graph.add_node("bug_reviewer", bug_reviewer)
    graph.add_node("security_reviewer", security_reviewer)
    graph.add_node("test_reviewer", test_reviewer)
    graph.add_node("critic_filter", critic_filter)

    graph.add_edge(START, "prepare_diff")
    graph.add_edge("prepare_diff", "bug_reviewer")
    graph.add_edge("prepare_diff", "security_reviewer")
    graph.add_edge("prepare_diff", "test_reviewer")
    graph.add_edge("bug_reviewer", "critic_filter")
    graph.add_edge("security_reviewer", "critic_filter")
    graph.add_edge("test_reviewer", "critic_filter")
    graph.add_edge("critic_filter", END)

    return graph.compile()


async def run_pr_review(
    pr_title: str,
    pr_author: str,
    raw_files: list[dict],
    min_confidence: float | None = None,
    repo_owner: str = "",
    repo_name: str = "",
    head_sha: str = "",
    github_client: GitHubClient | None = None,
    structured_runner: StructuredCallable | None = None,
) -> ReviewOutput:
    """Execute the full LangGraph PR review pipeline and return validated output."""
    settings = get_settings()
    if structured_runner is None and not settings.gemini_api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in .env to run Gemini PR reviews."
        )

    app = build_review_graph(
        structured_runner=structured_runner,
        github_client=github_client,
    )
    final_state = await app.ainvoke(
        {
            "pr_title": pr_title,
            "pr_author": pr_author,
            "repo_owner": repo_owner,
            "repo_name": repo_name,
            "head_sha": head_sha,
            "raw_files": raw_files,
            "min_confidence": min_confidence
            if min_confidence is not None
            else settings.min_finding_confidence,
        }
    )

    return ReviewOutput(
        summary=final_state.get("summary", "Review completed."),
        risk_level=final_state.get("risk_level", "low"),
        findings=final_state.get("validated_findings", []),
        token_usage=final_state.get("total_tokens", {}),
    )
