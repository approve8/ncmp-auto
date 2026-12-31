"""Built-in human-friendly strategy presets for Settings and the Onboarding Wizard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StrategyPreset:
    key: str
    label: str
    summary: str
    values: dict[str, Any]


STRATEGY_PRESETS: tuple[StrategyPreset, ...] = (
    StrategyPreset(
        key="stable_keep",
        label="极稳保级（推荐）",
        summary="较长拟人间隔、开启防连号与长停顿、每周最多休 2 天、目标 340 分。",
        values={
            "enable_extra": True,
            "base_daily_limit": 5,
            "extra_daily_limit": 15,
            "score_min": 3,
            "score_max": 5,
            "score_weights": [0.25, 0.5, 0.25],
            "delay_min_sec": 22.0,
            "delay_max_sec": 40.0,
            "first_delay_enabled": True,
            "shuffle_works": True,
            "long_pause_prob": 0.22,
            "max_consecutive_same_score": 2,
            "risk_cooldown_hours": 12.0,
            "random_skip_enabled": True,
            "random_skip_prob": 0.15,
            "max_skip_days_per_week": 2,
            "target_period_score": 340.0,
            "enable_multi_dimension": True,
        },
    ),
    StrategyPreset(
        key="low_freq",
        label="佛系低频",
        summary="额外评定减半、更宽延时与更高随机休息率，适合求稳省心的老账号。",
        values={
            "enable_extra": True,
            "base_daily_limit": 5,
            "extra_daily_limit": 8,
            "score_min": 3,
            "score_max": 5,
            "score_weights": [0.25, 0.5, 0.25],
            "delay_min_sec": 28.0,
            "delay_max_sec": 50.0,
            "first_delay_enabled": True,
            "shuffle_works": True,
            "long_pause_prob": 0.3,
            "max_consecutive_same_score": 2,
            "risk_cooldown_hours": 18.0,
            "random_skip_enabled": True,
            "random_skip_prob": 0.25,
            "max_skip_days_per_week": 2,
            "target_period_score": 330.0,
            "enable_multi_dimension": True,
        },
    ),
    StrategyPreset(
        key="full_score",
        label="全量满评",
        summary="关闭随机跳过、基础+额外满额执行，目标设为 520 分。",
        values={
            "enable_extra": True,
            "base_daily_limit": 5,
            "extra_daily_limit": 15,
            "score_min": 3,
            "score_max": 5,
            "score_weights": [0.25, 0.5, 0.25],
            "delay_min_sec": 20.0,
            "delay_max_sec": 36.0,
            "first_delay_enabled": True,
            "shuffle_works": True,
            "long_pause_prob": 0.18,
            "max_consecutive_same_score": 3,
            "risk_cooldown_hours": 12.0,
            "random_skip_enabled": False,
            "random_skip_prob": 0.0,
            "max_skip_days_per_week": 0,
            "target_period_score": 520.0,
            "enable_multi_dimension": True,
        },
    ),
)

PRESET_BY_KEY: dict[str, StrategyPreset] = {p.key: p for p in STRATEGY_PRESETS}
