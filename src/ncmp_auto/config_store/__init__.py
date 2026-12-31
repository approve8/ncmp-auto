"""Modular configuration package separating models, loading, validation, and persistence."""

from __future__ import annotations

from .loader import load_config
from .models import (
    DEFAULT_CONFIG_PATH,
    AccountScope,
    ApiConfig,
    AppConfig,
    AuthConfig,
    CookieAccount,
    LoggingConfig,
    NotifyConfig,
    StorageConfig,
    StrategyConfig,
    delete_cookie_account,
    find_cookie_account,
    get_active_account,
    parse_raw_cookie,
    rename_cookie_account,
    resolve_account_scope,
    resolve_effective_target_score,
    switch_cookie_account,
    upsert_cookie_account,
)
from .persistence import atomic_write_text, save_app_config, save_cookies
from .presets import PRESET_BY_KEY, STRATEGY_PRESETS, StrategyPreset
from .validator import VALID_NOTIFY_CHANNELS, apply_validated_updates, snapshot_config, validate_config

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "PRESET_BY_KEY",
    "STRATEGY_PRESETS",
    "VALID_NOTIFY_CHANNELS",
    "AccountScope",
    "ApiConfig",
    "AppConfig",
    "AuthConfig",
    "CookieAccount",
    "LoggingConfig",
    "NotifyConfig",
    "StorageConfig",
    "StrategyConfig",
    "StrategyPreset",
    "apply_validated_updates",
    "atomic_write_text",
    "delete_cookie_account",
    "find_cookie_account",
    "get_active_account",
    "load_config",
    "parse_raw_cookie",
    "rename_cookie_account",
    "resolve_account_scope",
    "resolve_effective_target_score",
    "save_app_config",
    "save_cookies",
    "snapshot_config",
    "switch_cookie_account",
    "upsert_cookie_account",
    "validate_config",
]
