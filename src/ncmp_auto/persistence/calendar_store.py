"""Account-isolated 4-week calendar plan, skip tracking, and qualification safety guard."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Sequence

from .history_store import HistoryStore
from .models import PeriodWindow, VALID_PLAN_MODES, now_cst
from .state_store import StateStore

_DEFAULT_ANCHOR_MONDAY = date(2026, 12, 7)
_DEFAULT_ANCHOR_PERIOD = 1


class CalendarStore:
    """Manages 4-week period anchors and account-isolated calendar/skip state."""

    def __init__(self, state_store: StateStore, history_store: HistoryStore) -> None:
        self._state = state_store
        self._history = history_store

    def save_period_anchor(self, period: int, week_in_period: int, ref_date: str | None = None) -> None:
        if not (isinstance(period, int) and period >= 1):
            raise ValueError(f"period 必须为 >= 1 的整数，当前为 {period!r}")
        if not (isinstance(week_in_period, int) and 1 <= week_in_period <= 4):
            raise ValueError(f"week_in_period 必须在 1~4 之间，当前为 {week_in_period!r}")
        d = date.fromisoformat(ref_date) if ref_date else now_cst().date()
        cur_monday = d - timedelta(days=d.weekday())
        start_monday = cur_monday - timedelta(days=7 * (week_in_period - 1))

        def _apply(state: dict[str, Any]) -> None:
            state["period_anchor"] = {
                "period": int(period),
                "start_monday": start_monday.isoformat(),
            }

        self._state.mutate_state(_apply)

    def get_period_window(self, offset: int = 0, ref_date: str | None = None) -> PeriodWindow:
        target_date = date.fromisoformat(ref_date) if ref_date else now_cst().date()
        anchor_raw = self._state.read_state().get("period_anchor")
        anchor_monday = _DEFAULT_ANCHOR_MONDAY
        anchor_period = _DEFAULT_ANCHOR_PERIOD
        synced = False

        if isinstance(anchor_raw, dict):
            raw_p = anchor_raw.get("period")
            raw_s = anchor_raw.get("start_monday")
            if isinstance(raw_p, int) and raw_p >= 1 and isinstance(raw_s, str):
                try:
                    parsed = date.fromisoformat(raw_s)
                    if parsed.weekday() == 0:
                        anchor_monday = parsed
                        anchor_period = raw_p
                        synced = True
                except ValueError:
                    pass

        delta_days = (target_date - anchor_monday).days
        period_delta = (delta_days // 28) + int(offset)
        p_start = anchor_monday + timedelta(days=28 * period_delta)
        p_end = p_start + timedelta(days=27)
        p_idx = max(1, anchor_period + period_delta)
        weeks = [
            [(p_start + timedelta(days=w * 7 + i)).isoformat() for i in range(7)]
            for w in range(4)
        ]
        return PeriodWindow(
            period_index=p_idx,
            is_synced=synced,
            start_date=p_start.isoformat(),
            end_date=p_end.isoformat(),
            weeks=weeks,
        )

    @staticmethod
    def _collect_account_plan_map(
        state: dict[str, Any],
        account_scope: str | None,
        legacy_scopes: Sequence[str] = (),
    ) -> dict[str, str]:
        if not account_scope:
            return {}
        raw = state.get("account_calendar_plans")
        if not isinstance(raw, dict):
            return {}
        merged: dict[str, str] = {}
        for key in (*legacy_scopes, account_scope):
            if not key:
                continue
            acc_map = raw.get(key)
            if isinstance(acc_map, dict):
                for k, v in acc_map.items():
                    if isinstance(k, str) and str(v) in VALID_PLAN_MODES:
                        merged[k] = str(v)
        return merged

    def get_calendar_plan(
        self,
        *,
        account_scope: str | None = None,
        include_global_fallback: bool = True,
        legacy_scopes: Sequence[str] = (),
    ) -> dict[str, str]:
        state = self._state.read_state()
        result: dict[str, str] = {}
        if include_global_fallback or not account_scope:
            raw_global = state.get("calendar_plan")
            if isinstance(raw_global, dict):
                for k, v in raw_global.items():
                    if isinstance(k, str) and str(v) in VALID_PLAN_MODES:
                        result[k] = str(v)
        if account_scope:
            result.update(self._collect_account_plan_map(state, account_scope, legacy_scopes))
        return result

    def get_day_plan_detail(
        self,
        date_cst: str,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> tuple[str | None, str]:
        state = self._state.read_state()
        if account_scope:
            acc_plan = self._collect_account_plan_map(state, account_scope, legacy_scopes)
            if date_cst in acc_plan:
                return acc_plan[date_cst], "account"
        raw_global = state.get("calendar_plan")
        if isinstance(raw_global, dict):
            val = raw_global.get(date_cst)
            if isinstance(val, str) and val in VALID_PLAN_MODES:
                return val, "global"
        return None, "none"

    def get_day_plan(
        self,
        date_cst: str,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> str | None:
        mode, _source = self.get_day_plan_detail(
            date_cst,
            account_scope=account_scope,
            legacy_scopes=legacy_scopes,
        )
        return mode

    def set_day_plan(
        self,
        date_cst: str,
        mode: str | None,
        *,
        account_scope: str | None = None,
    ) -> None:
        self.set_bulk_day_plans({date_cst: mode}, account_scope=account_scope)

    def set_bulk_day_plans(
        self,
        plans: dict[str, str | None],
        *,
        account_scope: str | None = None,
    ) -> None:
        if not plans:
            return

        def _apply(state: dict[str, Any]) -> None:
            if account_scope:
                all_plans = state.setdefault("account_calendar_plans", {})
                if not isinstance(all_plans, dict):
                    all_plans = {}
                    state["account_calendar_plans"] = all_plans
                target_map = all_plans.setdefault(account_scope, {})
                if not isinstance(target_map, dict):
                    target_map = {}
                    all_plans[account_scope] = target_map
            else:
                target_map = state.setdefault("calendar_plan", {})
                if not isinstance(target_map, dict):
                    target_map = {}
                    state["calendar_plan"] = target_map
            for day_str, mode in plans.items():
                if mode is None:
                    target_map.pop(day_str, None)
                elif mode in VALID_PLAN_MODES:
                    target_map[day_str] = mode
                else:
                    raise ValueError(f"不支持的日历计划状态: {mode!r}")

        self._state.mutate_state(_apply)

    def record_skipped_day(
        self,
        date_cst: str,
        mode: str,
        *,
        account_scope: str | None = None,
    ) -> None:
        def _apply(state: dict[str, Any]) -> None:
            if account_scope:
                all_skipped = state.setdefault("account_skipped_days", {})
                if not isinstance(all_skipped, dict):
                    all_skipped = {}
                    state["account_skipped_days"] = all_skipped
                acc_skipped = all_skipped.setdefault(account_scope, {})
                if not isinstance(acc_skipped, dict):
                    acc_skipped = {}
                    all_skipped[account_scope] = acc_skipped
                acc_skipped[date_cst] = mode
                return
            skipped = state.setdefault("skipped_days", {})
            if not isinstance(skipped, dict):
                skipped = {}
                state["skipped_days"] = skipped
            skipped[date_cst] = mode

        self._state.mutate_state(_apply)

    def get_skipped_days(
        self,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
    ) -> dict[str, str]:
        state = self._state.read_state()
        if account_scope:
            all_skipped = state.get("account_skipped_days")
            if not isinstance(all_skipped, dict):
                return {}
            result: dict[str, str] = {}
            for key in (*legacy_scopes, account_scope):
                if not key:
                    continue
                acc_map = all_skipped.get(key)
                if isinstance(acc_map, dict):
                    result.update({str(k): str(v) for k, v in acc_map.items()})
            return result
        raw = state.get("skipped_days")
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items()}

    def get_completed_dates(
        self,
        user_id: str | None = None,
        *,
        strict_empty: bool = False,
    ) -> set[str]:
        filter_uid = (user_id or "").strip()
        if strict_empty and not filter_uid:
            return set()
        done = self._history.get_completed_dates_from_history(
            user_id=filter_uid or None,
            strict_empty=strict_empty,
        )
        accounts_map = self._state.read_state().get("accounts", {})
        targets = (
            [(filter_uid, accounts_map.get(filter_uid))]
            if filter_uid
            else list(accounts_map.items())
        )
        for _uid, acc in targets:
            if not isinstance(acc, dict):
                continue
            daily_counts = acc.get("daily_counts")
            if isinstance(daily_counts, dict):
                for day_str, bucket in daily_counts.items():
                    if isinstance(bucket, dict):
                        total = int(bucket.get("base", 0)) + int(bucket.get("extra", 0))
                        if total > 0:
                            done.add(str(day_str))
        return done

    def count_week_skips(
        self,
        date_cst: str,
        user_id: str | None = None,
        *,
        account_scope: str | None = None,
        legacy_scopes: Sequence[str] = (),
        strict_empty: bool = False,
    ) -> int:
        d = date.fromisoformat(date_cst)
        monday = d - timedelta(days=d.weekday())
        week_dates = {(monday + timedelta(days=i)).isoformat() for i in range(7)}
        completed = self.get_completed_dates(user_id=user_id, strict_empty=strict_empty)
        eff_plan = self.get_calendar_plan(account_scope=account_scope, legacy_scopes=legacy_scopes)
        skipped_days = self.get_skipped_days(account_scope=account_scope, legacy_scopes=legacy_scopes)
        count = 0
        for day_str in week_dates:
            if day_str in completed:
                continue
            if eff_plan.get(day_str) in {"manual_skip", "auto_skip"} or day_str in skipped_days:
                count += 1
        return count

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
        period_score, period_idx = self._state.get_account_period_score(user_id)
        if period_score is None:
            return False, 0.0, 0.0
        window = self.get_period_window(offset=0, ref_date=today_cst)
        if period_idx is not None and period_idx != window.period_index:
            return False, 0.0, 0.0
        eff_plan = self.get_calendar_plan(account_scope=account_scope, legacy_scopes=legacy_scopes)
        remaining_rate_days = sum(
            1
            for wk in window.weeks
            for d_str in wk
            if d_str > today_cst and eff_plan.get(d_str) not in {"manual_skip", "auto_skip"}
        )
        projected = float(period_score) + remaining_rate_days * max(0.0, float(est_daily_pts))
        return projected < float(safety_line), float(period_score), projected
