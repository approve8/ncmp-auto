"""Persistence exceptions, dataclasses (`slots=True` on EvaluationRecord), and UTC+8 helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ..logger import CST

VALID_PLAN_MODES = {"manual_rate", "manual_skip", "auto_rate", "auto_skip"}


class StorageError(RuntimeError):
    """Base error for persistent state storage failures."""

    def __init__(self, message: str, *, backup_available: bool = False) -> None:
        super().__init__(message)
        self.backup_available = backup_available


class StateCorruptedError(StorageError):
    """Raised when `state.json` cannot be decoded as valid UTF-8 JSON."""


class StateSchemaError(StorageError):
    """Raised when `state.json` JSON parses but violates the required schema."""


class StatePermissionError(StorageError):
    """Raised when `state.json` cannot be read or written due to OS permissions."""


class StateLockError(StorageError):
    """Raised when acquiring the state/history file lock times out."""


def now_cst() -> datetime:
    """Return current time in Beijing time (UTC+8) without requiring tzdata."""
    return datetime.now(tz=CST)


def get_week_id(dt: datetime | None = None) -> str:
    """Return ISO week identifier in CST, e.g. `2026-W52`."""
    current = (dt or now_cst()).astimezone(CST)
    iso_year, iso_week, _ = current.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def week_date_range(week_id: str) -> tuple[str, str]:
    """Return (monday_date, sunday_date) strings for an ISO week id like `2026-W52`."""
    year_str, week_str = week_id.split("-W", 1)
    monday = datetime.fromisocalendar(int(year_str), int(week_str), 1).date()
    sunday = monday + timedelta(days=6)
    return monday.isoformat(), sunday.isoformat()


def file_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def is_valid_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


@dataclass
class PeriodWindow:
    period_index: int
    is_synced: bool
    start_date: str
    end_date: str
    weeks: list[list[str]] = field(default_factory=list)


@dataclass(slots=True)
class EvaluationRecord:
    timestamp_cst: str
    date_cst: str
    week_id: str
    user_id: str
    nickname: str
    task_id: str
    work_id: str
    song_name: str
    task_kind: str  # "base" | "extra"
    score: int
    success: bool
    receipt_code: int
    receipt_message: str
    dry_run: bool = False
    wait_sec: float | None = None
    is_long_pause: bool = False
    dimension_scores: dict[str, int] | None = None


@dataclass
class WeeklyScoreSnapshot:
    week_id: str
    weekly_score: float | None = None
    period_score: float | None = None
    period_index: int | None = None
    week_in_period: int | None = None
    updated_at_cst: str = ""


@dataclass
class WeeklyReport:
    week_id: str
    start_date: str
    end_date: str
    active_days: int = 0
    base_count: int = 0
    extra_count: int = 0
    total_count: int = 0
    success_count: int = 0
    failed_count: int = 0
    dry_run_count: int = 0
    risk_events: int = 0
    multi_dim_count: int = 0
    avg_wait_sec: float | None = None
    score_histogram: dict[int, int] = field(default_factory=dict)
    api_weekly_scores: dict[str, float] = field(default_factory=dict)
    api_period_scores: dict[str, float] = field(default_factory=dict)
    account_nicknames: dict[str, str] = field(default_factory=dict)
    account_snapshots: dict[str, WeeklyScoreSnapshot] = field(default_factory=dict)

    @property
    def success_rate(self) -> float:
        effective = self.success_count + self.failed_count
        if effective == 0:
            return 0.0
        return (self.success_count / effective) * 100.0


def format_score_label(record: EvaluationRecord, *, compact: bool = False) -> str:
    """Format single- or three-dimensional evaluation scores for tables and calendar details."""
    if not record.dimension_scores:
        return str(record.score) if compact else f"{record.score} 分"
    if compact:
        short = "/".join(f"{k[:1]}{v}" for k, v in record.dimension_scores.items())
        return f"{record.score} ({short})"
    full = " / ".join(f"{k} {v}分" for k, v in record.dimension_scores.items())
    return f"综合 {record.score} 分 [三维度: {full}]"


def _fast_same_day_seconds(ts_cst: str) -> int | None:
    """Fast-path integer seconds-since-midnight for strict `YYYY-MM-DD HH:MM:SS` strings."""
    if len(ts_cst) == 19 and ts_cst[10] == " " and ts_cst[13] == ":" and ts_cst[16] == ":":
        try:
            hh = int(ts_cst[11:13])
            mm = int(ts_cst[14:16])
            ss = int(ts_cst[17:19])
            if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                return hh * 3600 + mm * 60 + ss
        except ValueError:
            return None
    return None


def format_interval_label(record: EvaluationRecord, prev_record: EvaluationRecord | None = None) -> str:
    """Format a song's waiting interval using O(1) fast-path delta for standard CST timestamps."""
    if record.wait_sec is not None:
        if record.is_long_pause:
            return f"{record.wait_sec:.1f}s (长停顿)"
        return f"{record.wait_sec:.1f}s"

    if prev_record is not None and prev_record.date_cst == record.date_cst:
        s_cur = _fast_same_day_seconds(record.timestamp_cst)
        s_prev = _fast_same_day_seconds(prev_record.timestamp_cst)
        if s_cur is not None and s_prev is not None:
            diff = s_cur - s_prev
            if 0 <= diff <= 600:
                return f"~{diff}s"
        else:
            try:
                t_cur = datetime.strptime(record.timestamp_cst, "%Y-%m-%d %H:%M:%S")
                t_prev = datetime.strptime(prev_record.timestamp_cst, "%Y-%m-%d %H:%M:%S")
                diff_f = (t_cur - t_prev).total_seconds()
                if 0 <= diff_f <= 600:
                    return f"~{diff_f:.0f}s"
            except ValueError:
                pass
    return "-"
