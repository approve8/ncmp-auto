"""Exceptions, constants, and data models for the NetEase Cloud Music Partner API client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .privacy import redact_sensitive_text

RISK_CONTROL_CODES = {8821, 460, 405, -462}
AUTH_EXPIRED_CODES = {301}


class NcmError(RuntimeError):
    """Base error for NetEase Cloud Music client failures."""

    def __init__(self, message: str, code: int | None = None, payload: dict[str, Any] | None = None):
        super().__init__(redact_sensitive_text(message))
        self.code = code
        self.payload = payload or {}


class AuthExpiredError(NcmError):
    """Raised when login credentials are missing or expired (e.g. code 301)."""


class RiskControlError(NcmError):
    """Raised when NetEase triggers anti-bot / behavior captcha verification (e.g. code 8821)."""


class ApiRequestError(NcmError):
    """Raised on network errors, malformed responses, or unexpected API errors."""


class WriteOutcomeUncertainError(ApiRequestError):
    """Raised when a mutating API request fails with an unknown server outcome (never auto-retry)."""

    def __init__(
        self,
        message: str,
        *,
        task_id: str = "",
        work_id: str = "",
        stage: str = "evaluate",
        code: int | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.task_id = task_id
        self.work_id = work_id
        self.stage = stage


@dataclass
class AccountInfo:
    user_id: str
    nickname: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PartnerHomeInfo:
    period: int | None = None
    week: int | None = None
    weekly_score: float | None = None
    period_score: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PartnerWork:
    task_id: str
    work_id: str
    song_name: str = ""
    artist_name: str = ""
    resource_id: str = ""
    completed: bool = False
    is_extra: bool = False
    is_multi_dimension: bool = False
    dimensions: list[dict[str, str]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class DailyTaskInfo:
    task_id: str
    status: str = ""
    completed: bool = False
    weekly_score: float | None = None
    count: int = 0
    completed_count: int = 0
    platform_extra_limit: int | None = None
    works: list[PartnerWork] = field(default_factory=list)
    extra_works: list[PartnerWork] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvaluateReceipt:
    code: int
    message: str
    success: bool
    cur_score: int | None = None
    today_extend_eva_num: int | None = None
    skipped_abnormal: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class QrStatus:
    code: int
    message: str
    music_u: str = ""
    csrf: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class StatusSnapshot:
    account: AccountInfo
    task: DailyTaskInfo
    home_info: PartnerHomeInfo | None = None
    weekly_score: float | None = None
    period_score: float | None = None
    period_anchor: tuple[int, int] | None = None
    extra_count: int = 0
