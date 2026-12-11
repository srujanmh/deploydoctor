"""Optional LLM layer over any OpenAI-compatible chat API (Groq by default; free tier).

Env vars:
    LLM_API_KEY   (falls back to GROQ_API_KEY, then OPENAI_API_KEY)
    LLM_BASE_URL  default https://api.groq.com/openai/v1
    LLM_MODEL     default llama-3.3-70b-versatile

The LLM only ever sees the REDACTED log, a trimmed version of it, and the
rule engine's findings as grounding.
"""
from __future__ import annotations

import json
import os
import re

import httpx

TIMEOUT = 25.0
MAX_LOG_CHARS = 9000


def _config() -> tuple[str | None, str, str]:
    key = os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")
    base = os.getenv("LLM_BASE_URL")
    if not base:
        base = "https://api.openai.com/v1" if (not os.getenv("LLM_API_KEY") and not os.getenv("GROQ_API_KEY")
                                                and os.getenv("OPENAI_API_KEY")) else "https://api.groq.com/openai/v1"
    model = os.getenv("LLM_MODEL") or ("gpt-4o-mini" if "openai.com" in base else "llama-3.3-70b-versatile")
    return key, base.rstrip("/"), model


def llm_available() -> bool:
    return bool(_config()[0])


def model_name() -> str | None:
    key, _, model = _config()
    return model if key else None


SYSTEM = """You are DeployDoctor, a senior SRE who fixes failed builds and deployments for student hackathon teams.
You get a REDACTED build/deploy log plus findings from a deterministic rule engine.
Rules:
- Find the single ROOT cause. Later errors are often knock-on effects of the first real one.
- If the rule engine's top finding is right, agree with it and add specifics from the log (file names, versions, line numbers).
- If it's wrong or empty, say so and give your own diagnosis.
- Fix steps must be concrete and copy-pasteable. Keep them short. No generic advice like "check your code".
- Only include a patch if you are confident; patch content must be the exact text to put in the file.
Respond with JSON only, matching:
{"summary": str (<= 12 words), "root_cause": str (2-3 sentences, plain English),
 "fix_steps": [str, ...] (2-5 items), "patch": {"path": str, "content": str, "note": str} | null,
 "confidence": float 0-1, "agrees_with_rules": bool}"""


def _as_confidence(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


def _trim(log: str) -> str:
    if len(log) <= MAX_LOG_CHARS:
        return log
    head = log[:1500]
    tail = log[-(MAX_LOG_CHARS - 1600):]
    return f"{head}\n...[{len(log) - len(head) - len(tail)} chars trimmed]...\n{tail}"


def _grounding(rules: dict) -> str:
    out = []
    for f in rules.get("findings", [])[:4]:
        ev = "; ".join(f"L{e['line']}: {e['text'][:160]}" for e in f["evidence"][:2])
        out.append(f"- [{f['id']}] {f['title']}{' (likely symptom)' if f.get('symptom') else ''} :: {ev}")
    return "\n".join(out) or "- (no signature matched)"


async def explain(rules: dict, user_context: str = "") -> dict | None:
    key, base, model = _config()
    if not key:
        return None
    prompt = (
        f"Detected platform(s): {', '.join(rules['platforms']) or 'unknown'}; stack: {', '.join(rules['stacks']) or 'unknown'}\n"
        f"Rule engine findings (highest-ranked first):\n{_grounding(rules)}\n"
        + (f"User context: {user_context[:500]}\n" if user_context else "")
        + f"\nLOG:\n```\n{_trim(rules['redacted_log'])}\n```"
    )
    body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.post(f"{base}/chat/completions", json=body,
                                  headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]
    except Exception as exc:  # network, quota, bad key: degrade to rules-only
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}", "model": model}

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", text)
        if not m:
            return {"error": "LLM returned non-JSON output", "model": model}
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {"error": "LLM returned malformed JSON", "model": model}

    patch = data.get("patch") if isinstance(data.get("patch"), dict) else None
    return {
        "model": model,
        "summary": str(data.get("summary", ""))[:160],
        "root_cause": str(data.get("root_cause", ""))[:1200],
        "fix_steps": [str(s)[:500] for s in (data.get("fix_steps") or [])][:6],
        "patch": ({"path": str(patch.get("path", ""))[:120], "content": str(patch.get("content", ""))[:4000],
                   "note": str(patch.get("note", ""))[:300], "mode": "ai"} if patch and patch.get("content") else None),
        "confidence": _as_confidence(data.get("confidence")),
        "agrees_with_rules": bool(data.get("agrees_with_rules", True)),
    }
