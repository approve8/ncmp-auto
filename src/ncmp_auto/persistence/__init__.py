"""Modular persistence package separating state, history, calendar plans, and reporting."""

from __future__ import annotations

from .calendar_store import CalendarStore
from .history_store import HistoryStore
from .models import (
    VALID_PLAN_MODES,
    EvaluationRecord,
    PeriodWindow,
    StateCorruptedError,
    StateLockError,
    StatePermissionError,
    StateSchemaError,
    StorageError,
    WeeklyReport,
    WeeklyScoreSnapshot,
    format_interval_label,
    format_score_label,
    get_week_id,
    now_cst,
    week_date_range,
)
from .report_store import ReportStore, format_weekly_report
from .state_store import StateStore

__all__ = [
    "VALID_PLAN_MODES",
    "CalendarStore",
    "EvaluationRecord",
    "HistoryStore",
    "PeriodWindow",
    "ReportStore",
    "StateCorruptedError",
    "StateLockError",
    "StatePermissionError",
    "StateSchemaError",
    "StateStore",
    "StorageError",
    "WeeklyReport",
    "WeeklyScoreSnapshot",
    "format_interval_label",
    "format_score_label",
    "format_weekly_report",
    "get_week_id",
    "now_cst",
    "week_date_range",
]
