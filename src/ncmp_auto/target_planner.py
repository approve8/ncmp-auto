"""Target-score period planner: decide which remaining days to rate so a period reaches a target score."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable, Mapping

RATE_MODE = "manual_rate"
# auto_skip keeps the qualification/target guard active: it can only turn a rest day into a rating day.
SKIP_MODE = "auto_skip"


@dataclass(frozen=True)
class ObservedDailyRate:
    """Empirical daily score rate derived from real synced official period score snapshots."""

    rate: float | None
    sample_days: int
    score_delta: float
    completed_days_between: int
    source_label: str


@dataclass(frozen=True)
class TargetProgressStatus:
    """Read-only health check comparing current period plan against the target score."""

    target_score: float
    current_score: float
    score_source: str
    daily_pts: float
    remaining_days: int
    planned_rate_days: int
    projected_score: float
    gap_to_target: float
    max_reachable: float
    on_track: bool
    feasible: bool
    needs_replan: bool


def estimate_observed_daily_pts(
    samples: Iterable[Mapping[str, Any]],
    *,
    completed_dates: Iterable[str],
    period_dates: Iterable[str] | None = None,
    period_index: int | None = None,
) -> ObservedDailyRate:
    """Estimate actual points gained per completed evaluation day from synced official samples.

    Strictly returns `rate=None` when fewer than 2 distinct valid sample dates exist or when
    the delta/day count is insufficient or implausible — never fabricates a number.
    """
    period_set = set(period_dates) if period_dates is not None else None
    done_set = set(completed_dates)

    by_date: dict[str, float] = {}
    for item in samples:
        if not isinstance(item, Mapping):
            continue
        d_str = str(item.get("date") or "").strip()
        raw_sc = item.get("score")
        if not d_str or isinstance(raw_sc, bool) or not isinstance(raw_sc, (int, float)):
            continue
        if period_index is not None and item.get("period_index") != period_index:
            continue
        if period_set is not None and d_str not in period_set:
            continue
        by_date[d_str] = float(raw_sc)

    ordered = sorted(by_date.items(), key=lambda kv: kv[0])
    if len(ordered) < 2:
        return ObservedDailyRate(
            rate=None,
            sample_days=len(ordered),
            score_delta=0.0,
            completed_days_between=0,
            source_label="样本不足，沿用公式估算",
        )

    first_date, first_score = ordered[0]
    last_date, last_score = ordered[-1]
    delta = last_score - first_score
    days_between = sum(1 for d in done_set if first_date < d <= last_date)
    if delta <= 0 or days_between <= 0:
        return ObservedDailyRate(
            rate=None,
            sample_days=len(ordered),
            score_delta=round(delta, 2),
            completed_days_between=days_between,
            source_label="样本不足，沿用公式估算",
        )

    raw_rate = delta / days_between
    if not (1.0 <= raw_rate <= 60.0):
        return ObservedDailyRate(
            rate=None,
            sample_days=len(ordered),
            score_delta=round(delta, 2),
            completed_days_between=days_between,
            source_label="样本波动过大，沿用公式估算",
        )

    rate = round(raw_rate, 1)
    return ObservedDailyRate(
        rate=rate,
        sample_days=len(ordered),
        score_delta=round(delta, 2),
        completed_days_between=days_between,
        source_label=f"本期实测 {rate:g} 分/天（{len(ordered)}天采样/{days_between}评定日）",
    )


def evaluate_target_progress(
    period_weeks: list[list[str]],
    *,
    today_str: str,
    target_score: float,
    current_score: float,
    score_source: str,
    daily_pts: float,
    completed_dates: Iterable[str] = (),
    effective_plan: Mapping[str, str] | None = None,
) -> TargetProgressStatus:
    """Evaluate whether the current period plan stays on track to reach `target_score`."""
    done = set(completed_dates)
    plan_map = effective_plan or {}
    remaining = [d for wk in period_weeks for d in wk if d >= today_str and d not in done]
    planned_rate = [d for d in remaining if plan_map.get(d) not in {"manual_skip", "auto_skip"}]

    pts_per_day = max(0.0, float(daily_pts))
    cur = float(current_score)
    tgt = float(target_score)
    projected = cur + len(planned_rate) * pts_per_day
    max_reach = cur + len(remaining) * pts_per_day
    gap = max(0.0, tgt - cur)
    on_track = projected + 1e-9 >= tgt
    feasible = max_reach + 1e-9 >= tgt
    needs_replan = (not on_track) and (len(remaining) > len(planned_rate))
    return TargetProgressStatus(
        target_score=tgt,
        current_score=cur,
        score_source=score_source,
        daily_pts=pts_per_day,
        remaining_days=len(remaining),
        planned_rate_days=len(planned_rate),
        projected_score=projected,
        gap_to_target=gap,
        max_reachable=max_reach,
        on_track=on_track,
        feasible=feasible,
        needs_replan=needs_replan,
    )


@dataclass
class TargetPlanResult:
    target_score: float
    current_score: float
    daily_pts: float
    remaining_days: int
    min_days: int  # rating days strictly needed to reach the target
    rate_days: int
    skip_days: int
    projected_score: float
    feasible: bool
    plan: dict[str, str] = field(default_factory=dict)

    @property
    def max_reachable(self) -> float:
        return self.current_score + self.remaining_days * self.daily_pts


def _neighbors(day_str: str) -> tuple[str, str]:
    d = date.fromisoformat(day_str)
    return (d - timedelta(days=1)).isoformat(), (d + timedelta(days=1)).isoformat()


def _pick_skip_days(
    period_weeks: list[list[str]],
    remaining: list[str],
    want: int,
    today_str: str,
    past_skips: set[str],
    max_skip_per_week: int,
    rng: random.Random,
) -> set[str]:
    """Spread `want` rest days across weeks (weekly cap, avoid back-to-back rests where possible)."""
    week_of = {d: i for i, wk in enumerate(period_weeks) for d in wk}
    cap = [
        max(0, max_skip_per_week - sum(1 for d in wk if d < today_str and d in past_skips))
        for wk in period_weeks
    ]
    per_week = [0] * len(period_weeks)
    chosen: set[str] = set()
    for _ in range(max(0, want)):
        pool = [d for d in remaining if d not in chosen and per_week[week_of[d]] < cap[week_of[d]]]
        if not pool:
            break
        blocked = chosen | past_skips
        spaced = [d for d in pool if blocked.isdisjoint(_neighbors(d))]
        pool = spaced or pool
        least = min(per_week[week_of[d]] for d in pool)
        pool = [d for d in pool if per_week[week_of[d]] == least]
        pick = rng.choice(pool)
        chosen.add(pick)
        per_week[week_of[pick]] += 1
    return chosen


def plan_period_for_target(
    period_weeks: list[list[str]],
    *,
    today_str: str,
    target_score: float,
    current_score: float,
    daily_pts: float,
    completed_dates: Iterable[str] = (),
    past_skip_dates: Iterable[str] = (),
    max_skip_per_week: int = 2,
    buffer_days: int = 1,
    rng: random.Random | None = None,
) -> TargetPlanResult:
    """Plan the remaining (today or later, not completed) days of a period to reach `target_score`.

    Rates exactly enough days (plus `buffer_days` safety margin) and spreads the rest as rest days.
    If the target is unreachable, every remaining day is planned as a rating day and `feasible=False`.
    """
    if daily_pts <= 0:
        raise ValueError("每日预计得分必须大于 0")
    if target_score <= 0:
        raise ValueError("目标分数必须大于 0")
    rng = rng or random.Random()
    done = set(completed_dates)
    remaining = [d for wk in period_weeks for d in wk if d >= today_str and d not in done]

    need_pts = max(0.0, float(target_score) - float(current_score))
    min_days = math.ceil(need_pts / daily_pts - 1e-9) if need_pts > 0 else 0
    feasible = min_days <= len(remaining)
    required = min(len(remaining), min_days + (max(0, int(buffer_days)) if min_days > 0 else 0))

    skips: set[str] = set()
    if feasible:
        skips = _pick_skip_days(
            period_weeks,
            remaining,
            len(remaining) - required,
            today_str,
            set(past_skip_dates),
            max_skip_per_week,
            rng,
        )
    plan = {d: (SKIP_MODE if d in skips else RATE_MODE) for d in remaining}
    rate_days = len(remaining) - len(skips)
    return TargetPlanResult(
        target_score=float(target_score),
        current_score=float(current_score),
        daily_pts=float(daily_pts),
        remaining_days=len(remaining),
        min_days=min_days,
        rate_days=rate_days,
        skip_days=len(skips),
        projected_score=float(current_score) + rate_days * float(daily_pts),
        feasible=feasible,
        plan=plan,
    )
