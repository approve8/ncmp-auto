"""Backward-compatible `ProgressStore` facade over modular `ncmp_auto.persistence` stores."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Sequence, TypeVar

from .persistence import (
    VALID_PLAN_MODES,
    CalendarStore,
    EvaluationRecord,
    HistoryStore,
    PeriodWindow,
    ReportStore,
    StateCorruptedError,
    StateLockError,
    StatePermissionError,
    StateSchemaError,
    StateStore,
    StorageError,
    WeeklyReport,
    WeeklyScoreSnapshot,
    format_interval_label,
    format_score_label,
    format_weekly_report,
    get_week_id,
    now_cst,
    week_date_range,
)

_T = TypeVar("_T")

__all__ = [
    "VALID_PLAN_MODES",
    "EvaluationRecord",
    "PeriodWindow",
    "ProgressStore",
    "StateCorruptedError",
    "StateLockError",
    "StatePermissionError",
    "StateSchemaError",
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


class ProgressStore:
    """Unified compatibility facade composing state, history, calendar, and report stores."""

    def __init__(self, data_dir: str | Path = "data") -> None:
        self.data_dir = Path(data_dir)
        self.state_store = StateStore(self.data_dir)
        self.history_store = HistoryStore(self.data_dir)
        self.calendar_store = CalendarStore(self.state_store, self.history_store)
        self.report_store = ReportStore(self.state_store, self.history_store)

        self.history_path = self.history_store.history_path
        self.state_path = self.state_store.state_path
        self.backup_state_path = self.state_store.backup_state_path
        self.state_lock_path = self.state_store.state_lock_path
        self.history_lock_path = self.history_store.history_lock_path

    @property
    def mutation_seq(self) -> int:
        return self.state_store.mutation_seq + self.history_store.mutation_seq

    @mutation_seq.setter
    def mutation_seq(self, value: int) -> None:
        self.state_store.mutation_seq = int(value)

    @property
    def malformed_line_count(self) -> int:
        return self.history_store.malformed_line_count

    # --- State delegation ---

    def has_valid_backup(self) -> bool:
        return self.state_store.has_valid_backup()

    def load_state(self) -> dict[str, Any]:
        return self.state_store.load_state()

    def save_state(self, state: dict[str, Any]) -> None:
        self.state_store.save_state(state)

    def mutate_state(self, mutator: Callable[[dict[str, Any]], _T]) -> _T:
        return self.state_store.mutate_state(mutator)

    def recover_state_from_backup(self) -> Path | None:
        return self.state_store.recover_state_from_backup()

    def reset_corrupted_state(self) -> Path | None:
        return self.state_store.reset_corrupted_state()

    def update_account_state(self, user_id: str, nickname: str, **kwargs: Any) -> None:
        self.state_store.update_account_state(user_id, nickname, **kwargs)

    def get_account_period_score(self, user_id: str | None = None) -> tuple[float | None, int | None]:
        return self.state_store.get_account_period_score(user_id)

    def get_period_score_samples(
        self,
        user_id: str | None,
        *,
        period_index: int | None = None,
    ) -> list[dict[str, Any]]:
        return self.state_store.get_period_score_samples(user_id, period_index=period_index)

    def get_account_weekly_score_for_week(self, user_id: str | None, week_id: str) -> float | None:
        return self.state_store.get_account_weekly_score_for_week(user_id, week_id)

    def get_today_counts(self, user_id: str, today_cst: str) -> tuple[int, int]:
        return self.state_store.get_today_counts(user_id, today_cst)

    def set_risk_cooldown(self, user_id: str, nickname: str, hours: float, reason: str) -> str:
        return self.state_store.set_risk_cooldown(user_id, nickname, hours, reason)

    def get_active_risk_cooldown(self, user_id: str | None = None, *, strict_empty: bool = False) -> tuple[str, str, str] | None:
        return self.state_store.get_active_risk_cooldown(user_id, strict_empty=strict_empty)

    def get_any_active_risk_cooldown(self) -> tuple[str, str, str] | None:
        return self.state_store.get_any_active_risk_cooldown()

    def clear_risk_cooldown(self, user_id: str | None = None) -> None:
        self.state_store.clear_risk_cooldown(user_id)

    def should_auto_refresh(self, user_id: str, interval_hours: float) -> bool:
        return self.state_store.should_auto_refresh(user_id, interval_hours)

    # --- History delegation ---

    def append_record(self, record: EvaluationRecord) -> None:
        self.history_store.append_record(record, backup_available_fn=self.state_store.has_valid_backup)
        if record.success and not record.dry_run:
            self.state_store.update_account_state(
                record.user_id,
                record.nickname,
                increment_date=record.date_cst,
                increment_kind=record.task_kind,
            )

    def load_records(self) -> list[EvaluationRecord]:
        return self.history_store.load_records()

    def get_total_count(self) -> int:
        return self.history_store.get_total_count()

    def get_available_weeks(self) -> list[str]:
        return self.history_store.get_available_weeks()

    def get_records_for_dates(
        self,
        dates: Iterable[str],
        *,
        user_id: str | None = None,
        strict_empty: bool = False,
    ) -> list[EvaluationRecord]:
        return self.history_store.get_records_for_dates(dates, user_id=user_id, strict_empty=strict_empty)

    def query_records(
        self,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        strict_empty: bool = False,
    ) -> list[tuple[EvaluationRecord, str]]:
        return self.history_store.query_records(
            week_id=week_id,
            user_id=user_id,
            query=query,
            include_dry_run=include_dry_run,
            only_dry_run=only_dry_run,
            start_date=start_date,
            end_date=end_date,
            strict_empty=strict_empty,
        )

    def export_records_csv(
        self,
        dest_path: str | Path,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        strict_empty: bool = False,
        reverse_order: bool = False,
    ) -> int:
        return self.history_store.export_records_csv(
            dest_path,
            week_id=week_id,
            user_id=user_id,
            query=query,
            include_dry_run=include_dry_run,
            only_dry_run=only_dry_run,
            start_date=start_date,
            end_date=end_date,
            strict_empty=strict_empty,
            reverse_order=reverse_order,
        )

    # --- Calendar delegation ---

    def save_period_anchor(self, period: int, week_in_period: int, ref_date: str | None = None) -> None:
        self.calendar_store.save_period_anchor(period, week_in_period, ref_date=ref_date)

    def get_period_window(self, offset: int = 0, ref_date: str | None = None) -> PeriodWindow:
        return self.calendar_store.get_period_window(offset=offset, ref_date=ref_date)

    def get_calendar_plan(
        self,
        *,
        account_scope: str | None = None,
        include_global_fallback: bool = True,
        legacy_scopes: Sequence[str] = (),
    ) -> dict[str, str]:
        return self.calendar_store.get_calendar_plan(
            account_scope=account_scope,
            include_global_fallback=include_global_fallback,
            legacy_scopes=legacy_scopes,
        )

    def get_day_plan_detail(
        self,
        date_cst: str,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> tuple[str | None, str]:
        return self.calendar_store.get_day_plan_detail(
            date_cst,
            account_scope=account_scope,
            legacy_scopes=legacy_scopes,
        )

    def get_day_plan(
        self,
        date_cst: str,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> str | None:
        return self.calendar_store.get_day_plan(
            date_cst,
            account_scope=account_scope,
            legacy_scopes=legacy_scopes,
        )

    def set_day_plan(self, date_cst: str, mode: str | None, *, account_scope: str | None = None) -> None:
        self.calendar_store.set_day_plan(date_cst, mode, account_scope=account_scope)

    def set_bulk_day_plans(self, plans: dict[str, str | None], *, account_scope: str | None = None) -> None:
        self.calendar_store.set_bulk_day_plans(plans, account_scope=account_scope)

    def record_skipped_day(self, date_cst: str, mode: str, *, account_scope: str | None = None) -> None:
        self.calendar_store.record_skipped_day(date_cst, mode, account_scope=account_scope)

    def get_skipped_days(
        self,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> dict[str, str]:
        return self.calendar_store.get_skipped_days(account_scope=account_scope, legacy_scopes=legacy_scopes)

    def get_completed_dates(self, user_id: str | None = None, *, strict_empty: bool = False) -> set[str]:
        return self.calendar_store.get_completed_dates(user_id=user_id, strict_empty=strict_empty)

    def count_week_skips(
        self,
        date_cst: str,
        user_id: str | None = None,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
        strict_empty: bool = False,
    ) -> int:
        return self.calendar_store.count_week_skips(
            date_cst,
            user_id=user_id,
            account_scope=account_scope,
            legacy_scopes=legacy_scopes,
            strict_empty=strict_empty,
        )

    def is_qualification_at_risk(
        self,
        today_cst: str,
        user_id: str | None,
        est_daily_pts: float,
        *,
        safety_line: float = 330.0,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> tuple[bool, float, float]:
        return self.calendar_store.is_qualification_at_risk(
            today_cst,
            user_id,
            est_daily_pts,
            safety_line=safety_line,
            account_scope=account_scope,
            legacy_scopes=legacy_scopes,
        )

    # --- Reporting delegation ---

    def build_weekly_report(
        self,
        week_id: str | None = None,
        user_id: str | None = None,
        *,
        strict_empty: bool = False,
    ) -> WeeklyReport:
        return self.report_store.build_weekly_report(
            week_id=week_id,
            user_id=user_id,
            strict_empty=strict_empty,
        )
