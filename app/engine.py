"""Log diagnosis engine: deterministic signature matching + context detection.

The rule engine always runs and works offline. The optional LLM layer
(see llm.py) only explains and extends what the rules found, so the demo never
depends on an API being up.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .redact import redact
from .signatures import SIGNATURES, Signature

MAX_HITS_PER_SIGNATURE = 5
SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}

PLATFORM_HINTS: list[tuple[str, re.Pattern[str]]] = [
    ("Vercel", re.compile(r"vercel|Running build in .{0,20}(Washington|iad1)|\.vercel\.app", re.I)),
    ("Render", re.compile(r"render\.com|==> (Cloning from|Running build command|Build successful|Deploying)|onrender\.com", re.I)),
    ("Netlify", re.compile(r"netlify", re.I)),
    ("Heroku", re.compile(r"heroku|Error R\d{2}|-----> (Building|Python app detected|Node\.js app detected)", re.I)),
    ("Railway", re.compile(r"railway|nixpacks", re.I)),
    ("GitHub Actions", re.compile(r"##\[(error|group)\]|Run actions/|GITHUB_WORKSPACE", re.I)),
    ("Docker", re.compile(r"^#\d+ \[|^Step \d+/\d+ :|\bdocker (?:build|run|compose)\b|failed to solve|^FROM \S+", re.M)),
    ("Fly.io", re.compile(r"fly\.io|flyctl", re.I)),
    ("AWS", re.compile(r"\bAWS\b|Elastic Beanstalk|amazonaws\.com|Lambda", re.I)),
]

STACK_HINTS: list[tuple[str, re.Pattern[str]]] = [
    ("Python", re.compile(r"Traceback \(most recent call last\)|pip install|requirements\.txt|\.py\"?, line \d+|python3?\b|uvicorn|gunicorn", re.I)),
    ("Node.js", re.compile(r"npm (ERR!|WARN|run)|node_modules|package\.json|yarn|pnpm|\.m?[jt]sx?:\d+|webpack|vite|next build|Node\.js v\d+|node:\w+:\d+|\bnode \S+\.m?js", re.I)),
]

# Lines that look like errors, used for the excerpt and the "unrecognised" fallback.
ERRORISH = re.compile(
    r"(\berror\b|ERR!|Traceback|Exception|\bfatal\b|\bfailed\b|exited with|exit code [1-9]|panic:|Killed|not found|denied)",
    re.I)
NOISE = re.compile(r"(npm WARN deprecated|warning: |0 errors?|errors?: 0|without errors|-error-|\berror-free\b)", re.I)


def _fmt(template: str, values: dict) -> str:
    safe = defaultdict(lambda: "it", {k: v for k, v in values.items() if v})
    try:
        return template.format_map(safe)
    except (ValueError, IndexError):
        return template


def _detect(hints: list[tuple[str, re.Pattern[str]]], text: str) -> list[str]:
    return [name for name, rx in hints if rx.search(text)]


def _match(sig: Signature, lines: list[str]) -> tuple[list[dict], dict]:
    hits: list[dict] = []
    captured: dict[str, str] = {}
    for i, line in enumerate(lines):
        for rx in sig.compiled:
            m = rx.search(line)
            if not m:
                continue
            groups = {k: v for k, v in m.groupdict().items() if v}
            for k, v in groups.items():
                captured.setdefault(k, v.strip())
            hits.append({"line": i + 1, "text": line.strip()[:400], "match": m.group(0)[:200]})
            break
        if len(hits) >= MAX_HITS_PER_SIGNATURE:
            break
    return hits, captured


def diagnose_rules(raw_log: str) -> dict:
    log, redactions = redact(raw_log)
    log = log.replace("\r\n", "\n")
    lines = log.split("\n")

    findings = []
    for sig in SIGNATURES:
        hits, values = _match(sig, lines)
        if not hits:
            continue
        finding = {
            "id": sig.id,
            "title": sig.title,
            "category": sig.category,
            "severity": sig.severity,
            "priority": sig.priority,
            "symptom": sig.symptom,
            "cause": _fmt(sig.cause, values),
            "fixes": [_fmt(f, values) for f in sig.fixes],
            "patches": sig.patch(values) if sig.patch else [],
            "evidence": hits,
            "values": values,
            "first_line": hits[0]["line"],
        }
        if sig.refine:
            finding.update(sig.refine(values))
        findings.append(finding)

    # Root-cause ranking:
    #  1. real causes beat symptoms ("no open ports" is what you see when the app crashed at boot)
    #  2. then signature priority
    #  3. then whichever error appeared EARLIEST (later errors are usually knock-on effects)
    findings.sort(key=lambda f: (f["symptom"], -f["priority"], f["first_line"]))
    if findings:
        findings[0]["is_root_cause"] = True

    error_lines = [
        {"line": i + 1, "text": ln.strip()[:400]}
        for i, ln in enumerate(lines)
        if ln.strip() and ERRORISH.search(ln) and not NOISE.search(ln)
    ]

    top = findings[0] if findings else None
    confidence = 0.0
    if top:
        confidence = min(0.97, 0.55 + 0.04 * len(top["evidence"]) + 0.003 * top["priority"])

    return {
        "summary": top["title"] if top else "No known failure signature matched",
        "root_cause": top["cause"] if top else None,
        "confidence": round(confidence, 2),
        "platforms": _detect(PLATFORM_HINTS, log),
        "stacks": _detect(STACK_HINTS, log),
        "findings": findings,
        "error_excerpt": error_lines[-12:],
        "stats": {
            "lines": len(lines),
            "signatures_checked": len(SIGNATURES),
            "signatures_matched": len(findings),
            "redactions": redactions,
        },
        "redacted_log": log,
        "engine": "rules",
    }
