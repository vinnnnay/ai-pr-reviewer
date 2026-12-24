# Implementation Guide — AI PR Monitor & Code Review Dashboard

## 1. Project Summary
**AI PR Monitor & Code Review Dashboard** lets you paste **any public GitHub repository URL** into a web dashboard, continuously monitor its open Pull Requests (PRs), run a multi-agent code & security review using **Google Gemini**, and view, edit, or optionally publish line-by-line code fix suggestions back to GitHub.

### Locked Stack & Defaults
* **LLM Provider:** **Google Gemini API** (`GEMINI_API_KEY`, via `langchain-google-genai` / `google-genai`, e.g. `gemini-2.5-flash` for fast reviewer passes and critic synthesis)
* **Agent Orchestration:** **LangGraph** + **Pydantic v2**
* **Backend & Scheduler:** **Python 3.11+**, **FastAPI**, **APScheduler**, **httpx**
* **Static Pre-Checks:** **Ruff** + **Bandit** (run on Python diffs before LLM passes)
* **Database:** **SQLModel** (**SQLite** locally; **PostgreSQL / Neon** for cloud deployment)
* **Frontend Dashboard:** **Next.js (App Router)** + **Tailwind CSS**
* **GitHub Access:** Works on public repos out-of-the-box (60 req/hr) or with an optional **Fine-Grained Read-Only `GITHUB_TOKEN`** in `.env` (5,000 req/hr; optional write scope if publishing/applying fixes)
* **Ownership & Action Guardrail (Suggest-Only vs. Owner Mode):**
  * **Someone else's repo (`external_suggest_only`):** Automatically detected via GitHub `permissions.push == false`. Direct code edits/commits are **disabled**—you can only view AI reviews, edit/copy suggested fixes in the dashboard, or manually click to post a review suggestion comment.
  * **Your own repo (`owned_writable`):** Automatically detected via GitHub `permissions.push == true`. Unlocks direct actions: posting one-click GitHub ```` ```suggestion ```` blocks or applying an approved fix commit to the PR branch.
* **Hosting (Zero-AWS):** Vercel (Frontend) + Render / Railway (FastAPI Backend) + Neon / Supabase (PostgreSQL)

---

## 2. System Architecture

```mermaid
flowchart TD
    UI["Next.js Dashboard (Paste Repo URL / View Diffs / Approve Fixes)"] -->|REST API| API["FastAPI Backend"]
    API --> DB[("SQLite / PostgreSQL")]
    Poll["APScheduler Poller (every 3-5 min)"] -->|ETag Poll| GH["GitHub REST API"]
    Poll -->|New PR or head_sha| Engine["LangGraph + Gemini Review Engine"]
    Engine --> Static["Static Tools (ruff / bandit)"]
    Engine --> Agents["Parallel Gemini Reviewers: Bug / Security / Tests"]
    Agents --> Critic["Critic & Line-Validator Node"]
    Critic --> DB
    UI -->|Human-approved Suggestion| API
    API -->|Post Review Comment| GH
```

---

## 3. Repository Structure

```text
ai-pr-reviewer/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app + CORS + APScheduler startup/shutdown
│   │   ├── config.py            # Pydantic BaseSettings (.env config)
│   │   ├── db.py                # SQLModel engine & session dependency
│   │   ├── models.py            # SQLModel tables + API request/response schemas
│   │   ├── github_client.py     # Async httpx client (ETag polling, PRs, files, post review)
│   │   ├── diff_parser.py       # Parse unified patch hunks -> valid line numbers
│   │   ├── static_tools.py      # Run ruff & bandit safely on changed Python files
│   │   ├── poller.py            # Background job: sync repos & queue changed PRs
│   │   └── agent/
│   │       ├── schemas.py       # Pydantic Finding & ReviewResult models
│   │       ├── prompts.py       # System prompts for Bug, Security, Test, Critic
│   │       └── graph.py         # LangGraph StateGraph powered by Gemini API
│   ├── tests/                   # Pytest unit tests (mocked GitHub & Gemini)
│   ├── evals/                   # Sample buggy/clean PR diffs + run_evals.py
│   ├── Dockerfile
│   └── pyproject.toml
├── frontend/                    # Next.js App Router + Tailwind dashboard
│   ├── src/app/
│   │   ├── page.tsx             # Home: Add Repo bar, monitored repos, open PR feed
│   │   └── prs/[id]/page.tsx    # PR Workspace: Summary, diff view, inline AI fix cards
│   ├── package.json
│   └── Dockerfile
├── .github/workflows/
│   └── ci.yml                   # Automated ruff + pytest on push/PR
├── .env.example
├── docker-compose.yml
├── implementation.md
└── README.md
```

---

## 4. Environment Configuration (`.env.example`)

```env
# Required: Google Gemini API Key (from Google AI Studio)
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash

# Optional: GitHub Personal Access Token
# Read-only fine-grained token gives 5,000 req/hr for monitoring public repos.
# Add 'public_repo' (classic) or PR write scope if using "Post to GitHub".
GITHUB_TOKEN=

# Database (SQLite locally; swap to postgresql+psycopg://... in production)
DATABASE_URL=sqlite:///./pr_reviewer.db

# Poller & Review Guardrails
POLL_INTERVAL_SECONDS=300
AUTO_REVIEW_INITIAL_PRS=2
MIN_FINDING_CONFIDENCE=0.75
```

---

## 5. Database Schema (`SQLModel`)

### `monitored_repos`
| Column | Type | Notes |
| :--- | :--- | :--- |
| `id` | `int` (PK) | Auto-increment |
| `owner` | `str` | GitHub owner/org |
| `name` | `str` | Repository name |
| `repo_url` | `str` | Unique canonical URL |
| `default_branch` | `str` | e.g., `main` |
| `ownership_mode` | `str` | `owned_writable` (your repo) or `external_suggest_only` (someone else's repo) |
| `can_apply_changes` | `bool` | Derived from GitHub `permissions.push` (`False` for external repos) |
| `etag` | `str \| None` | Cached HTTP `ETag` for `304 Not Modified` polling |
| `last_synced_at` | `datetime \| None` | Last poll timestamp |
| `created_at` | `datetime` | UTC timestamp |

### `pull_requests`
| Column | Type | Notes |
| :--- | :--- | :--- |
| `id` | `int` (PK) | Auto-increment |
| `repo_id` | `int` (FK) | References `monitored_repos.id` |
| `pr_number` | `int` | GitHub PR number |
| `title` | `str` | PR title |
| `author` | `str` | PR author login |
| `state` | `str` | `open` / `closed` |
| `head_sha` | `str` | Latest commit SHA (triggers re-review only when changed) |
| `html_url` | `str` | Link to GitHub PR |
| `review_status` | `str` | `pending` / `reviewing` / `completed` / `failed` |
| `risk_level` | `str \| None` | `low` / `medium` / `high` |
| `summary` | `str \| None` | Plain-English PR summary |
| `updated_at` | `datetime` | UTC timestamp |

### `review_findings`
| Column | Type | Notes |
| :--- | :--- | :--- |
| `id` | `int` (PK) | Auto-increment |
| `pr_id` | `int` (FK) | References `pull_requests.id` |
| `file_path` | `str` | Relative file path in PR |
| `line_number` | `int` | Validated line number from diff hunk |
| `severity` | `str` | `critical` / `warning` / `suggestion` |
| `category` | `str` | `bug` / `security` / `tests` / `quality` |
| `title` | `str` | Short finding title |
| `explanation` | `str` | Why this matters |
| `original_code` | `str \| None` | Target snippet from diff |
| `suggested_code` | `str \| None` | Proposed fix snippet |
| `confidence` | `float` | `0.0` – `1.0` |
| `source_agent` | `str` | `bug` / `security` / `tests` / `static` |
| `user_edited_body` | `str \| None` | Human-edited comment before posting |
| `posted_to_github` | `bool` | Default `False` |
| `created_at` | `datetime` | UTC timestamp |

---

## 6. Backend API Contract (FastAPI)

* `POST /api/repos` — Accepts `{"repo_url": "https://github.com/owner/repo"}`, validates via GitHub API, detects `ownership_mode` (`owned_writable` vs `external_suggest_only` from `permissions.push`), saves repo, fetches open PRs, and queues initial reviews for the latest `AUTO_REVIEW_INITIAL_PRS` PRs.
* `GET /api/repos` — Lists monitored repos with `ownership_mode`, open PR counts, and latest sync status.
* `DELETE /api/repos/{repo_id}` — Stops monitoring and removes stored PRs/findings.
* `POST /api/repos/{repo_id}/sync` — Immediately triggers an ETag-aware PR sync.
* `GET /api/repos/{repo_id}/prs` — Lists PRs for a repo with `review_status` and `risk_level`.
* `GET /api/prs/{pr_id}` — Returns PR metadata, repo `ownership_mode`, summary, parsed file patches, and ordered findings.
* `POST /api/prs/{pr_id}/review` — Manually queues/re-runs the Gemini LangGraph review for a PR.
* `PATCH /api/findings/{finding_id}` — Saves user edits to explanation or `suggested_code`.
* `POST /api/findings/{finding_id}/post` — **(HITL)** Posts a formatted comment (with ```` ```suggestion ```` block when `suggested_code` is present) to the GitHub PR via `GITHUB_TOKEN`.
* `POST /api/findings/{finding_id}/apply` — **(Owner-Only Guardrail)** Applies/commits an approved code fix directly to the PR branch; returns `403 Forbidden` if `repo.can_apply_changes == False` (someone else's repo).

---

## 7. LangGraph + Gemini Review Pipeline

1. **`prepare_diff` Node:**
   * Calls `diff_parser.py` to strip lockfiles/binaries (`package-lock.json`, `uv.lock`, `*.png`, `dist/`) and extract valid target line numbers per file from `@@ -a,b +c,d @@` hunks.
   * Calls `static_tools.py` to run `ruff` and `bandit` on changed Python snippets.
2. **Parallel Reviewer Nodes** (using `gemini-2.5-flash` with `.with_structured_output(AgentFindings)`):
   * **`bug_reviewer`:** Logic errors, null/None handling, async pitfalls, unhandled exceptions.
   * **`security_reviewer`:** OWASP flaws (SQLi, SSRF, command injection, hardcoded secrets), enriched with `bandit` findings.
   * **`test_reviewer`:** Missing tests for new behavior, error-path test gaps, maintainability.
3. **`critic_filter` Node:**
   * Merges static findings + all 3 agent outputs.
   * Deduplicates findings targeting the same `(file_path, line_number)`.
   * Drops any finding whose `line_number` is not in the valid diff lines for `file_path`.
   * Filters out low-confidence nitpicks (`confidence < MIN_FINDING_CONFIDENCE`).
   * Uses Gemini to synthesize a 2–3 sentence PR summary and final `risk_level` (`low` / `medium` / `high`).

---

## 8. Phased Implementation Checklist

### Phase 1 — Backend Foundation & GitHub Diff Parser
- [ ] Create `backend/pyproject.toml`, `.env.example`, and `config.py`.
- [ ] Implement `db.py` and `models.py` (`monitored_repos`, `pull_requests`, `review_findings`).
- [ ] Implement `github_client.py` (URL parser, `GET /repos`, `GET /pulls` with `ETag`, `GET /pulls/{n}/files`, `POST /pulls/{n}/comments` or `/reviews`).
- [ ] Implement `diff_parser.py` (file filtering + unified patch hunk line-number mapper).

### Phase 2 — LangGraph + Gemini Multi-Agent Engine
- [ ] Implement `agent/schemas.py` (`Finding`, `AgentFindings`, `ReviewOutput`).
- [ ] Implement `static_tools.py` (`ruff` and `bandit` JSON runners).
- [ ] Implement `agent/prompts.py` and `agent/graph.py` (`prepare_diff` → parallel reviewers → `critic_filter`).

### Phase 3 — FastAPI Endpoints & Smart Poller
- [ ] Implement `poller.py` (`APScheduler` job checking `ETag` and `(pr_number, head_sha)`).
- [ ] Implement FastAPI routes in `main.py` (repos, PRs, manual review trigger, finding edit, HITL post to GitHub, and `403` guard on `/apply` for external repos).

### Phase 4 — Next.js Monitoring Dashboard
- [ ] Scaffold `frontend/` with Next.js App Router + Tailwind CSS.
- [ ] Build **Home Page**: Repo URL input form, repo cards (with `Suggest Only` vs `Owner Mode` badge), "Sync Now" button, open PR table with risk badges.
- [ ] Build **PR Review Page**: Summary banner, file diff view, inline AI finding cards, code suggestion box, "Edit", "Copy Markdown", "Post Suggestion to GitHub", and (enabled only in `Owner Mode`) "Apply Fix" buttons.

### Phase 5 — Tests, Gemini Evals & Deployment
- [ ] Write `pytest` unit tests (`diff_parser`, `critic_filter` validation, mocked GitHub ETag polling, FastAPI routes).
- [ ] Create `evals/sample_prs/` (10–15 synthetic buggy & clean diffs) + `evals/run_evals.py` to measure detection recall, false-positive rate, and average latency/tokens per PR.
- [ ] Add `Dockerfile`, `docker-compose.yml`, `.github/workflows/ci.yml`, and `README.md` with architecture diagram & benchmark results.

---

## 9. Verification Commands
```bash
# 1. Backend tests (mocked GitHub & Gemini)
cd backend && pytest

# 2. Run AI review benchmark against sample diffs
python -m evals.run_evals

# 3. Run full stack locally
docker compose up --build
```
