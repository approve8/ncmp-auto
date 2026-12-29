"""Unified privacy masking and redaction helpers for logs, exceptions, and diagnostics."""

from __future__ import annotations

import logging
import re
from typing import Any

SENSITIVE_KEYS = frozenset(
    {
        "music_u",
        "__csrf",
        "csrf",
        "csrf_token",
        "token",
        "accesstoken",
        "refreshtoken",
        "cookie",
        "set-cookie",
        "cellphone",
        "phone",
        "mobile",
        "email",
        "ip",
        "clientip",
        "remoteip",
        "secret",
        "password",
        "authorization",
    }
)


def mask_secret(value: str, prefix: int = 4, suffix: int = 4) -> str:
    """Return a masked representation of a secret so plaintext tokens are never logged."""
    if not value:
        return "(empty)"
    if len(value) <= prefix + suffix:
        return "*" * len(value)
    return f"{value[:prefix]}...{value[-suffix:]}"


def _mask_token_match(val: str) -> str:
    cleaned = val.strip()
    if not cleaned:
        return cleaned
    if "..." in cleaned and len(cleaned) <= 16:
        return cleaned
    if set(cleaned) <= {"*"}:
        return cleaned
    return mask_secret(cleaned, prefix=2, suffix=2)


# URL query / cookie / key=value assignments: MUSIC_U=xxx, __csrf=xxx, csrf_token=xxx
_KV_SECRET_RE = re.compile(
    r"(?i)(\b(?:MUSIC_U|__csrf|csrf_token|access_token|refresh_token|NCM_MUSIC_U|NCM_CSRF|NCM_COOKIE)\s*[=:]\s*)"
    r"(['\"]?)([^'\"\s;,&)}\]]+)\2"
)

# HTTP headers like `Cookie: ...`, `Set-Cookie: ...`, `Authorization: Bearer ...`
_HEADER_COOKIE_RE = re.compile(
    r"(?i)(\b(?:Set-Cookie|Cookie)\s*:\s*)([^\r\n]+)"
)
_AUTH_BEARER_RE = re.compile(
    r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{6,})"
)

# JSON or dict repr sensitive string fields: "cellphone": "13800138000"
_JSON_SECRET_RE = re.compile(
    r"""(?i)(['"](?:music_u|__csrf|csrf|csrf_token|token|accesstoken|refreshtoken|cookie|set-cookie|cellphone|phone|mobile|email|ip|clientip|remoteip|secret|password|authorization)['"]\s*:\s*)(['"])([^'"]*)\2"""
)

# Standalone China mobile numbers inside plain text
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")

# Email addresses inside plain text
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def redact_sensitive_text(text: str) -> str:
    """Redact credentials, cookies, URL tokens, phone numbers, and emails from text."""
    if not text:
        return text
    out = _HEADER_COOKIE_RE.sub(lambda m: f"{m.group(1)}<redacted>", text)
    out = _JSON_SECRET_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{_mask_token_match(m.group(3))}{m.group(2)}"
        if m.group(3)
        else m.group(0),
        out,
    )
    out = _KV_SECRET_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{_mask_token_match(m.group(3))}{m.group(2)}",
        out,
    )
    out = _AUTH_BEARER_RE.sub(lambda m: f"{m.group(1)}{_mask_token_match(m.group(2))}", out)
    out = _PHONE_RE.sub(r"\1****\3", out)
    out = _EMAIL_RE.sub(r"\1***\2", out)
    return out


def sanitize_payload(payload: Any) -> Any:
    """Recursively mask sensitive keys and redact credential snippets in nested structures."""
    if isinstance(payload, dict):
        sanitized: dict[str, Any] = {}
        for k, v in payload.items():
            key_lower = str(k).strip().lower()
            if key_lower in SENSITIVE_KEYS and isinstance(v, str) and v:
                sanitized[k] = mask_secret(v, prefix=2, suffix=2)
            else:
                sanitized[k] = sanitize_payload(v)
        return sanitized
    if isinstance(payload, list):
        return [sanitize_payload(item) for item in payload]
    if isinstance(payload, tuple):
        return tuple(sanitize_payload(item) for item in payload)
    if isinstance(payload, str):
        return redact_sensitive_text(payload)
    return payload


class RedactingFilter(logging.Filter):
    """Logging filter that redacts sensitive secrets from log messages and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
                record.args = ()
        if isinstance(record.exc_text, str) and record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)
        return True
