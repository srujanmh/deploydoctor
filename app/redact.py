"""Secret redaction.

Build logs routinely leak credentials (DB URLs with passwords, API keys echoed by
misconfigured scripts). Everything that DeployDoctor displays, or sends to an LLM,
passes through `redact()` first.
"""
from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("aws_access_key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    ("github_token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"), "[REDACTED_GITHUB_TOKEN]"),
    ("openai_like_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b"), "[REDACTED_API_KEY]"),
    ("groq_key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"), "[REDACTED_API_KEY]"),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED_GOOGLE_KEY]"),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    ("stripe_key", re.compile(r"\b(sk|rk)_(live|test)_[A-Za-z0-9]{16,}\b"), "[REDACTED_STRIPE_KEY]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    ("bearer", re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED]"),
    # scheme://user:password@host  -> keep user and host, hide password
    ("url_password", re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@]+:)([^\s@/]{3,})(@)"), r"\1[REDACTED]\3"),
    # KEY=value / "SECRET": "value" style assignments for obviously secret names
    ("secret_assignment", re.compile(
        r"(?i)\b([A-Z0-9_]*(?:SECRET|PASSWORD|PASSWD|TOKEN|API_KEY|APIKEY|PRIVATE_KEY)[A-Z0-9_]*)(\s*[=:]\s*[\"']?)"
        r"(?!os\.|process\.|getenv|environ|config\(|settings\.|\$\{|\$\(|\[REDACTED|None\b|null\b|undefined\b|true\b|false\b)"
        r"([^\s\"'\[\](){},;]{6,})"),
        r"\1\2[REDACTED]"),
]


def redact(text: str) -> tuple[str, list[str]]:
    """Return (redacted_text, list_of_rule_names_that_fired)."""
    fired: list[str] = []
    for name, pattern, repl in _RULES:
        text, n = pattern.subn(repl, text)
        if n:
            fired.append(name)
    return text, fired
