# AI PR Monitor & Code Review Dashboard

Paste any public GitHub repository URL into a Next.js dashboard, continuously monitor open Pull Requests via ETag-aware polling, run a multi-agent **LangGraph + Google Gemini** code & security review (enriched by **Ruff** and **Bandit**), and review, edit, copy, or optionally publish line-by-line code fix suggestions back to GitHub.

## Architecture

```mermaid
flowchart TD
    UI["Next.js Dashboard (Paste Repo URL / View Diffs / Approve Fixes)"] -->|REST API| API["FastAPI Backend"]
    API --> DB[("SQLite / PostgreSQL")]
    Poll["APScheduler Poller (ETag 304)"] -->|GitHub REST API| GH["GitHub"]
    Poll -->|New PR or head_sha changed| Engine["LangGraph + Gemini Review Engine"]
    Engine --> Static["Ruff + Bandit Static Pre-Checks"]
    Engine --> Agents["Parallel Gemini Reviewers: Bug / Security / Tests"]
    Agents --> Critic["Critic & Line-Validator Node"]
    Critic --> DB
    UI -->|Human-Approved Action| API
    API -->|Post Comment / Owner-Only Commit| GH
```

## Ownership & Action Guardrail

- **External Repos (`external_suggest_only`)**: Automatically detected via GitHub API `permissions.push == false`. Direct branch commits via `POST /api/findings/{id}/apply` are blocked with `403 Forbidden`. You can inspect diffs, edit AI suggestions, copy Markdown, or post review suggestion comments.
- **Your Own Repos (`owned_writable`)**: Detected via `permissions.push == true` when a `GITHUB_TOKEN` with push access is configured. Unlocks direct `Apply Fix to Branch` commits in addition to ```` ```suggestion ```` review comments.

## Quick Start (Local Development)

### 1. Configure Environment
```bash
cp .env.example .env
# Set GEMINI_API_KEY (required for live Gemini reviews)
# Optionally set GITHUB_TOKEN (increases rate limit from 60/hr to 5,000/hr and enables GitHub posting)
```

### 2. Run Backend (FastAPI + APScheduler)
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:app --reload --port 8000
```

### 3. Run Frontend (Next.js Dashboard)
```bash
cd frontend
npm install
npm run dev
```
Open   https://frontend-89vr.vercel.app  in your browser.

### 4. Run Full Stack with Docker
```bash
docker compose up --build
```

## Verification & Benchmarks

```bash
# Run unit & API tests (mocked GitHub & Gemini)
cd backend && pytest

# Run Ruff linter
ruff check app tests evals

# Run PR review eval benchmark (add --mock for offline CI without GEMINI_API_KEY)
python -m evals.run_evals --mock
```
