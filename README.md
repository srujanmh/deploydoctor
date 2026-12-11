# DeployDoctor

**Your deploy failed. Find out why in seconds.**

Paste a failed build or deploy log from Vercel, Render, Railway, Docker, Heroku or GitHub Actions. DeployDoctor finds the root cause, highlights the exact lines in your log and writes the fix. You can also point it at a GitHub repo *before* you deploy, and it tells you what's going to break and generates the config you're missing.

> Rack It Up 2026 · Theme: **Developer Tools & Infra**
> Live: `https://<your-app>.onrender.com` · Demo video: `<link>`

## The problem

Student and hackathon teams lose hours on the same few deployment failures: a hardcoded port, an env var that only exists in a local `.env`, `opencv-python` on a server with no display, a file-name case mismatch that only breaks on Linux, a 2 GB `torch` install on a 250 MB serverless limit. Deploy logs are long, noisy and full of knock-on errors, so the real cause is easy to miss, and pasting a whole log into a chatbot leaks your secrets.

## What it does

**1. Diagnose a failed deploy**
- Matches the log against **36 failure signatures (125 patterns)** covering dependencies, builds, runtime config, networking/ports, memory, Docker, git and platform limits.
- **Root-cause ranking**: separates the real cause from knock-on symptoms. "No open ports detected" is what you see *because* the app crashed on a missing `GROQ_API_KEY`, so it's ranked below that.
- Pulls specifics out of the log (module name, env var, port, file path) and writes the **patch**: the `requirements.txt` line (`cv2` → `opencv-python-headless`), the `.env.example` entry, `.gitattributes` for CRLF scripts, `vercel.json` rewrites, and more.
- **Evidence viewer**: click any evidence line to jump to it in the log.
- **Secret redaction first**: AWS/GitHub/OpenAI/Groq/Google/Stripe keys, JWTs, private keys and DB-URL passwords are stripped before anything is analysed or sent to an AI.
- **Optional AI second opinion** (any OpenAI-compatible API; Groq free tier by default). The LLM gets the *redacted* log plus the rule findings as grounding, and says whether it agrees. If the AI is down, the app still works.

**2. Check a repo before deploying**
- Reads a public GitHub repo (2 API calls + raw files, with an archive fallback when the API is rate-limited) and finds every deployable component, **monorepos included** (`backend/` + `frontend/`).
- Runs checks that predict real failures: hardcoded ports, `localhost` API URLs in frontend code, `.env` committed, hardcoded keys, env vars used but undocumented, FastAPI without uvicorn, Flask/Django without gunicorn, desktop OpenCV, heavy ML deps vs free-tier RAM, SPA routes that 404 on refresh, unpinned dependencies, missing lockfiles, committed `node_modules`/`venv`, model weights in git.
- Scores the repo (A–F) and **generates the missing files**: `Dockerfile` (per component, CPU-only torch and libGL when needed), `.env.example`, `render.yaml` blueprint, `vercel.json`, a fixed `requirements.txt`. Download them one by one or as a `.zip`.

## How it works

```mermaid
flowchart LR
  L[Raw log] --> R[Redactor]
  R --> E[Signature engine\n36 signatures / 125 regex]
  E --> K[Root-cause ranker\ncause > symptom, priority, first occurrence]
  K --> P[Patch generators]
  K -->|optional, redacted only| A[LLM second opinion]
  P --> UI
  A --> UI
  G[GitHub repo URL] --> F[Fetcher\nAPI tree + raw files\narchive fallback, cache]
  F --> C[Component detector\nmonorepo aware]
  C --> X[Readiness checks + score]
  X --> Gen[Config generators]
  Gen --> UI[Web UI]
```

| Layer | Tech |
|---|---|
| API | FastAPI (async), Pydantic, per-IP rate limit |
| Engine | Pure Python: regex signature library with named captures, ranking, patch generators |
| Repo fetch | httpx async, GitHub REST tree API + raw.githubusercontent, in-memory tarball fallback, TTL cache |
| AI (optional) | Any OpenAI-compatible chat API, JSON mode, 25 s timeout, graceful fallback |
| UI | Hand-written HTML/CSS/JS served by FastAPI, so there's no build step |
| Tests | pytest, 34 tests (engine, scanner, API) |

Everything in `app/repo_scan.py` and `app/engine.py` is a pure function, so it's unit-tested without the network.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env        # optional: add LLM_API_KEY / GITHUB_TOKEN
uvicorn app.main:app --reload
# open http://localhost:8000  (API docs at /docs)
pytest
```

## Deploy (Render, free)

1. Push this repo to GitHub.
2. Render → **New → Blueprint** → pick the repo (it reads `render.yaml`).
3. Add `LLM_API_KEY` (free at console.groq.com) and `GITHUB_TOKEN` (a fine-grained token with no permissions is enough) when prompted.
4. The health check is `/api/health`.

Also runs anywhere that runs a container (`Dockerfile`) or a Procfile (Railway, Heroku-style hosts).

## API

| Method | Path | Body |
|---|---|---|
| GET | `/api/health` | |
| POST | `/api/diagnose` | `{"log": "...", "use_ai": true}` |
| POST | `/api/scan` | `{"repo_url": "github.com/owner/repo"}` |
| GET | `/api/samples` | real failing logs used in the demo |
| GET | `/api/signatures` | the knowledge base |

## Environment variables

| Name | Required | Purpose |
|---|---|---|
| `LLM_API_KEY` | no | Enables the AI second opinion (falls back to `GROQ_API_KEY` / `OPENAI_API_KEY`) |
| `LLM_BASE_URL`, `LLM_MODEL` | no | Any OpenAI-compatible provider; default Groq `llama-3.3-70b-versatile` |
| `GITHUB_TOKEN` | no | Raises the GitHub API limit from 60 to 5,000 req/h |
| `RATE_LIMIT_PER_MIN` | no | Per-IP limit (default 30) |

## What's next

- GitHub App that comments the diagnosis on failed deploy checks
- One-click "open a PR with the generated files"
- CLI: `npx deploydoctor < build.log`
- Learning loop: unknown logs + AI diagnoses become candidate signatures

## Team

TEAM-VOID: Srujan M Hadagali
