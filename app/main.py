"""DeployDoctor API + static UI."""
from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import llm
from .engine import diagnose_rules
from .github import RepoError, fetch_repo
from .repo_scan import analyze
from .samples import SAMPLES
from .signatures import SIGNATURES

STATIC = Path(__file__).parent / "static"
MAX_LOG_BYTES = 400_000

app = FastAPI(title="DeployDoctor", version="1.0.0",
              description="Diagnose failed builds/deploys and check whether a repo is ready to deploy.")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
                   allow_methods=["GET", "POST"], allow_headers=["*"])

# tiny in-memory rate limiter (per IP), enough to protect the LLM key during judging
_hits: dict[str, list[float]] = {}
RATE_LIMIT = int(os.getenv("RATE_LIMIT_PER_MIN", "30"))


def _rate_limit(request: Request) -> None:
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
    now = time.time()
    recent = [t for t in _hits.get(ip, []) if now - t < 60]
    if len(recent) >= RATE_LIMIT:
        raise HTTPException(429, "Too many requests. Wait a minute.")
    recent.append(now)
    _hits[ip] = recent


class DiagnoseIn(BaseModel):
    log: str = Field(..., min_length=1)
    use_ai: bool = True
    context: str = ""


class ScanIn(BaseModel):
    repo_url: str = Field(..., min_length=3)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "ai": llm.llm_available(), "model": llm.model_name(), "signatures": len(SIGNATURES),
            "source": os.getenv("SOURCE_URL", "https://github.com/srujanmh/deploydoctor")}


@app.get("/api/samples")
def samples() -> list[dict]:
    return SAMPLES


@app.get("/api/signatures")
def signatures() -> list[dict]:
    return [{"id": s.id, "title": s.title, "category": s.category, "severity": s.severity,
             "patterns": len(s.patterns), "has_patch": s.patch is not None} for s in SIGNATURES]


@app.post("/api/diagnose")
async def diagnose(body: DiagnoseIn, request: Request) -> dict:
    _rate_limit(request)
    if len(body.log.encode()) > MAX_LOG_BYTES:
        # keep head + tail; the root cause is almost always near the end
        body.log = body.log[:50_000] + "\n...[truncated]...\n" + body.log[-300_000:]
    t0 = time.perf_counter()
    result = diagnose_rules(body.log)
    result["timing_ms"] = {"rules": round((time.perf_counter() - t0) * 1000, 1)}
    result["ai"] = None
    if body.use_ai and llm.llm_available():
        t1 = time.perf_counter()
        result["ai"] = await llm.explain(result, body.context)
        result["timing_ms"]["ai"] = round((time.perf_counter() - t1) * 1000)
        if result["ai"] and not result["ai"].get("error"):
            result["engine"] = "rules+ai"
    return result


@app.post("/api/scan")
async def scan(body: ScanIn, request: Request) -> dict:
    _rate_limit(request)
    t0 = time.perf_counter()
    try:
        snap = await fetch_repo(body.repo_url)
    except RepoError as e:
        raise HTTPException(e.status, str(e))
    t1 = time.perf_counter()
    report = analyze(snap.tree, snap.files, f"{snap.owner}/{snap.repo}")
    report.update({"branch": snap.branch, "description": snap.description, "stars": snap.stars,
                   "language": snap.language, "truncated": snap.truncated,
                   "url": f"https://github.com/{snap.owner}/{snap.repo}",
                   "timing_ms": {"fetch": round((t1 - t0) * 1000), "analyze": round((time.perf_counter() - t1) * 1000, 1)}})
    return report


@app.exception_handler(Exception)
async def unhandled(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": f"Internal error: {type(exc).__name__}"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
