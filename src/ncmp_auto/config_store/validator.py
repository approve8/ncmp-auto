"""Copy-on-validate configuration helpers and isolated runtime snapshots."""

from __future__ import annotations

import copy
from typing import Any

from .models import AppConfig


VALID_NOTIFY_CHANNELS = frozenset(
    {"generic", "feishu", "dingtalk", "wecom", "pushplus", "serverchan", "windows"}
)


def snapshot_config(cfg: AppConfig) -> AppConfig:
    """Return an isolated deep copy of `cfg` safe for background execution threads."""
    return copy.deepcopy(cfg)


def validate_config(cfg: AppConfig) -> AppConfig:
    """Validate an isolated copy of `cfg` without mutating the caller's instance."""
    candidate = snapshot_config(cfg)
    if int(candidate.api.timeout_sec) <= 0:
        raise ValueError(f"api.timeout_sec 必须大于 0（当前为 {candidate.api.timeout_sec!r}）")
    if int(candidate.api.retries) < 0:
        raise ValueError(f"api.retries 不能为负数（当前为 {candidate.api.retries!r}）")
    if float(candidate.strategy.risk_cooldown_hours) < 0:
        raise ValueError("strategy.risk_cooldown_hours 不能为负数")
    if int(candidate.strategy.base_daily_limit) < 0:
        raise ValueError("strategy.base_daily_limit 不能为负数")
    if int(candidate.strategy.extra_daily_limit) < 0:
        raise ValueError("strategy.extra_daily_limit 不能为负数")
    if int(candidate.strategy.max_consecutive_same_score) < 0:
        raise ValueError("strategy.max_consecutive_same_score 不能为负数")
    if not (0.0 <= float(candidate.strategy.long_pause_prob) <= 1.0):
        raise ValueError("strategy.long_pause_prob 必须在 0~1 之间")
    if not (0.0 <= float(candidate.strategy.random_skip_prob) <= 1.0):
        raise ValueError("strategy.random_skip_prob 必须在 0~1 之间")
    if not (0 <= int(candidate.strategy.max_skip_days_per_week) <= 7):
        raise ValueError("strategy.max_skip_days_per_week 必须在 0~7 之间")
    if float(candidate.strategy.target_period_score) <= 0:
        raise ValueError("strategy.target_period_score 必须大于 0")
    if not (0.0 <= float(candidate.strategy.multi_dim_prob) <= 1.0):
        raise ValueError("strategy.multi_dim_prob 必须在 0~1 之间")
    ch = str(candidate.notify.channel_type or "").strip().lower()
    if ch not in VALID_NOTIFY_CHANNELS:
        raise ValueError(f"不支持的通知渠道: {candidate.notify.channel_type!r}")
    candidate.notify.channel_type = ch
    if int(candidate.notify.timeout_sec) <= 0:
        raise ValueError("notify.timeout_sec 必须大于 0")
    if float(candidate.notify.cooldown_minutes) < 0:
        raise ValueError("notify.cooldown_minutes 不能为负数")

    # Delegate score range, weights, and delay constraint checks to RatingStrategy on the copy.
    from ..strategy import RatingStrategy

    RatingStrategy(candidate.strategy)
    return candidate


def apply_validated_updates(
    base_cfg: AppConfig,
    *,
    auth_updates: dict[str, Any] | None = None,
    strategy_updates: dict[str, Any] | None = None,
    api_updates: dict[str, Any] | None = None,
    notify_updates: dict[str, Any] | None = None,
) -> AppConfig:
    """Apply updates onto an isolated copy, validate strictly, and leave `base_cfg` untouched."""
    candidate = snapshot_config(base_cfg)
    if auth_updates:
        for key, value in auth_updates.items():
            if hasattr(candidate.auth, key):
                setattr(candidate.auth, key, value)
    if strategy_updates:
        for key, value in strategy_updates.items():
            if hasattr(candidate.strategy, key):
                setattr(candidate.strategy, key, value)
    if api_updates:
        for key, value in api_updates.items():
            if hasattr(candidate.api, key):
                setattr(candidate.api, key, value)
    if notify_updates:
        for key, value in notify_updates.items():
            if hasattr(candidate.notify, key):
                setattr(candidate.notify, key, value)
    return validate_config(candidate)
