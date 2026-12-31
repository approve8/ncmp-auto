"""Read-only GitHub Releases update checker (never downloads or executes remote code)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

import requests

from .privacy import redact_sensitive_text

DEFAULT_GITHUB_REPO = "approve8/ncmp-auto"
_VER_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")


@dataclass(frozen=True)
class ReleaseCheckResult:
    ok: bool
    current_version: str
    latest_version: str = ""
    has_update: bool = False
    html_url: str = ""
    release_notes: str = ""
    message: str = ""


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse version string like `v2.1.0` or `2.0` into `(major, minor, patch)`."""
    cleaned = (version or "").strip()
    m = _VER_RE.search(cleaned)
    if not m:
        return (0, 0, 0)
    return (
        int(m.group(1) or 0),
        int(m.group(2) or 0),
        int(m.group(3) or 0),
    )


def is_newer_version(current_version: str, latest_version: str) -> bool:
    """Return True strictly when `latest_version` is newer than `current_version`."""
    return parse_semver(latest_version) > parse_semver(current_version)


def check_github_release(
    current_version: str,
    *,
    repo: str = DEFAULT_GITHUB_REPO,
    timeout_sec: int = 8,
    http_get: Callable[..., Any] | None = None,
) -> ReleaseCheckResult:
    """Perform a read-only GET against GitHub Releases API to compare versions."""
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    fallback_url = f"https://github.com/{repo}/releases"
    get_fn = http_get or requests.get
    try:
        resp = get_fn(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"ncmp-auto/{current_version}",
            },
            timeout=max(1, int(timeout_sec)),
        )
        status = int(getattr(resp, "status_code", 0))
        if status == 404:
            return ReleaseCheckResult(
                ok=True,
                current_version=current_version,
                latest_version=current_version,
                has_update=False,
                html_url=fallback_url,
                message="仓库暂未发布 Release 版本。",
            )
        if status < 200 or status >= 300:
            return ReleaseCheckResult(
                ok=False,
                current_version=current_version,
                html_url=fallback_url,
                message=f"查询更新失败（HTTP {status}）。",
            )
        data = resp.json()
        if not isinstance(data, dict):
            return ReleaseCheckResult(
                ok=False,
                current_version=current_version,
                html_url=fallback_url,
                message="更新接口返回格式异常。",
            )
        tag = str(data.get("tag_name") or "").strip()
        latest = tag.lstrip("vV")
        html_url = str(data.get("html_url") or fallback_url).strip() or fallback_url
        notes = str(data.get("body") or "").strip()
        if len(notes) > 1200:
            notes = notes[:1200] + "\n..."
        has_upd = is_newer_version(current_version, latest)
        msg = (
            f"发现新版本 v{latest}（当前 v{current_version}）"
            if has_upd
            else f"当前已是最新版本（v{current_version}）"
        )
        return ReleaseCheckResult(
            ok=True,
            current_version=current_version,
            latest_version=latest,
            has_update=has_upd,
            html_url=html_url,
            release_notes=notes,
            message=msg,
        )
    except Exception as exc:
        return ReleaseCheckResult(
            ok=False,
            current_version=current_version,
            html_url=fallback_url,
            message=f"检查更新失败：{redact_sensitive_text(str(exc))}",
        )
