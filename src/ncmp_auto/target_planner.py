"""Target-score period planner: decide which remaining days to rate so a period reaches a target score."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable

RATE_MODE = "manual_rate"
# auto_skip keeps the existing <330 qualification guard active: it can only turn a rest day into a rating day.
SKIP_MODE = "auto_skip"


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
