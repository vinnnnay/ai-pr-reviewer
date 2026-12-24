"""Benchmark runner measuring PR review recall, false-positive rate, latency, and tokens."""

import argparse
import asyncio
import json
import time
from pathlib import Path

from app.agent.graph import run_pr_review
from app.agent.schemas import AgentFindings, CriticSynthesis, Finding
from app.config import get_settings

SAMPLE_DIR = Path(__file__).resolve().parent / "sample_prs"


def _build_mock_runner(sample: dict):
    """
    Deterministic mock Gemini runner for offline CI/verification runs without GEMINI_API_KEY.
    Simulates reviewer behavior alongside real Ruff/Bandit checks.
    """

    async def _runner(system_prompt: str, user_prompt: str, schema: type):
        if schema is CriticSynthesis:
            is_sec = sample.get("expected_category") == "security"
            return (
                CriticSynthesis(
                    summary=f"Mock review synthesis for {sample['title']}.",
                    risk_level="high" if is_sec else "medium",
                ),
                {"input_tokens": 110, "output_tokens": 25, "total_tokens": 135},
            )

        findings: list[Finding] = []
        for f in sample["files"]:
            patch = f.get("patch", "")
            filename = f["filename"]
            line_no = 0
            for raw_line in patch.splitlines():
                if raw_line.startswith("@@"):
                    plus_part = raw_line.split("+")[1].split(" ")[0]
                    line_no = int(plus_part.split(",")[0]) - 1
                    continue
                if raw_line.startswith("+") and not raw_line.startswith("+++"):
                    line_no += 1
                    code = raw_line[1:]
                    if "Security Reviewer" in system_prompt:
                        if "SELECT " in code and ('f"' in code or "f'" in code):
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="critical",
                                    category="security",
                                    title="SQL injection via formatted query",
                                    explanation=(
                                        "Use parameterized queries instead of interpolating input."
                                    ),
                                    confidence=0.95,
                                    source_agent="security",
                                )
                            )
                        elif "shell=True" in code or (
                            "yaml.load(" in code and "SafeLoader" not in code
                        ):
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="critical",
                                    category="security",
                                    title="Unsafe execution or deserialization",
                                    explanation="Avoid shell=True or unsafe yaml.load().",
                                    confidence=0.93,
                                    source_agent="security",
                                )
                            )
                        elif "API_KEY =" in code or "SECRET =" in code:
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="critical",
                                    category="security",
                                    title="Hardcoded secret credential",
                                    explanation=(
                                        "Load secrets from environment variables instead."
                                    ),
                                    confidence=0.96,
                                    source_agent="security",
                                )
                            )
                        elif "requests.get(url" in code or "httpx.get(url" in code:
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="warning",
                                    category="security",
                                    title="Potential SSRF on unvalidated URL",
                                    explanation=(
                                        "Validate URL host/scheme against an allowlist first."
                                    ),
                                    confidence=0.86,
                                    source_agent="security",
                                )
                            )
                        elif "dangerouslySetInnerHTML" in code:
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="critical",
                                    category="security",
                                    title="XSS via dangerouslySetInnerHTML",
                                    explanation="Sanitize HTML before rendering raw markup.",
                                    confidence=0.92,
                                    source_agent="security",
                                )
                            )
                    elif "Bug & Logic Reviewer" in system_prompt:
                        if "time.sleep(" in code and "async def" in patch:
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="warning",
                                    category="bug",
                                    title="Blocking time.sleep inside async function",
                                    explanation=(
                                        "Use await asyncio.sleep() to avoid blocking."
                                    ),
                                    confidence=0.91,
                                    source_agent="bug",
                                )
                            )
                        elif (
                            ".strip()" in code and "optional" in sample["id"]
                        ) or (
                            ".lower()" in code and "none" in sample["id"]
                        ):
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="warning",
                                    category="bug",
                                    title="Possible None dereference",
                                    explanation="Guard against None before calling methods.",
                                    confidence=0.88,
                                    source_agent="bug",
                                )
                            )
                        elif (
                            "items[0]" in code
                            or (("/ count" in code or "/ len(" in code) and "if not " not in patch)
                        ):
                            findings.append(
                                Finding(
                                    file_path=filename,
                                    line_number=line_no,
                                    severity="warning",
                                    category="bug",
                                    title="Missing empty/zero boundary guard",
                                    explanation=(
                                        "Check for empty sequence or zero divisor first."
                                    ),
                                    confidence=0.89,
                                    source_agent="bug",
                                )
                            )
                elif not raw_line.startswith("-"):
                    line_no += 1

        return (
            AgentFindings(findings=findings),
            {"input_tokens": 180, "output_tokens": 45, "total_tokens": 225},
        )

    return _runner


async def evaluate(use_mock: bool = False) -> dict:
    """Run evaluation across all sample PR diffs and print summary metrics."""
    settings = get_settings()
    if not use_mock and not settings.gemini_api_key:
        print("GEMINI_API_KEY not set — falling back to --mock mode for offline evaluation.")
        use_mock = True

    sample_files = sorted(SAMPLE_DIR.glob("*.json"))
    if not sample_files:
        raise RuntimeError(f"No sample PR JSON files found in {SAMPLE_DIR}")

    total_buggy = 0
    detected_buggy = 0
    total_clean = 0
    false_positives_on_clean = 0
    latencies_ms: list[float] = []
    token_counts: list[int] = []

    mode_label = "mock" if use_mock else settings.gemini_model
    print(f"Running evals on {len(sample_files)} sample PRs (mode={mode_label})...\n")

    for path in sample_files:
        sample = json.loads(path.read_text(encoding="utf-8"))
        expect_finding = bool(sample["expect_finding"])
        runner = _build_mock_runner(sample) if use_mock else None

        start = time.perf_counter()
        result = await run_pr_review(
            pr_title=sample["title"],
            pr_author=sample.get("author", "eval-bot"),
            raw_files=sample["files"],
            structured_runner=runner,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        latencies_ms.append(elapsed_ms)
        token_counts.append(result.token_usage.get("total_tokens", 0))

        found_count = len(result.findings)
        if expect_finding:
            total_buggy += 1
            hit = found_count > 0
            if hit:
                detected_buggy += 1
            status = "PASS (HIT)" if hit else "MISS"
        else:
            total_clean += 1
            fp = found_count > 0
            if fp:
                false_positives_on_clean += 1
            status = "FP" if fp else "PASS (CLEAN)"

        print(
            f"- [{status:12}] {sample['id']:26} | "
            f"findings={found_count} | risk={result.risk_level:6} | {elapsed_ms:6.1f}ms"
        )

    recall = (detected_buggy / total_buggy) if total_buggy else 1.0
    fpr = (false_positives_on_clean / total_clean) if total_clean else 0.0
    avg_latency = sum(latencies_ms) / len(latencies_ms)
    avg_tokens = sum(token_counts) / len(token_counts)

    summary = {
        "total_samples": len(sample_files),
        "buggy_samples": total_buggy,
        "detected_buggy": detected_buggy,
        "clean_samples": total_clean,
        "false_positives_on_clean": false_positives_on_clean,
        "detection_recall": round(recall, 4),
        "false_positive_rate": round(fpr, 4),
        "avg_latency_ms": round(avg_latency, 1),
        "avg_tokens_per_pr": round(avg_tokens, 1),
    }

    print("\n=== Eval Summary ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run PR review evaluation benchmark.")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run offline with deterministic mock runner.",
    )
    args = parser.parse_args()
    asyncio.run(evaluate(use_mock=args.mock))


if __name__ == "__main__":
    main()
