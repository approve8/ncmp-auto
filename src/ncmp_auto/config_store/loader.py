"""Layered configuration loading (env vars > YAML file > defaults)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from .models import DEFAULT_CONFIG_PATH, AppConfig, CookieAccount, get_active_account, parse_raw_cookie


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean environment value: {value!r}")


def _update_dataclass(obj: Any, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if hasattr(obj, key) and value is not None:
            setattr(obj, key, value)


def _normalize_weights(weights: Any) -> list[float] | None:
    if weights is None:
        return None
    if isinstance(weights, (list, tuple)):
        return [float(w) for w in weights]
    return None


def _normalize_dim_names(raw_names: Any) -> list[str]:
    default = ["词曲", "编曲", "演唱"]
    if raw_names is None:
        return list(default)
    if isinstance(raw_names, (list, tuple)):
        cleaned = [str(item).strip() for item in raw_names if str(item).strip()]
        return cleaned or list(default)
    if isinstance(raw_names, str):
        parts = [p.strip() for p in raw_names.replace("，", ",").replace("/", ",").split(",") if p.strip()]
        return parts or list(default)
    return list(default)


def _parse_accounts(raw_accounts: Any) -> list[CookieAccount]:
    if not isinstance(raw_accounts, list):
        return []
    result: list[CookieAccount] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_accounts, start=1):
        if not isinstance(item, dict):
            continue
        music_u = str(item.get("music_u") or "").strip()
        if not music_u:
            continue
        acc_id = str(item.get("id") or item.get("user_id") or f"acc_{idx}").strip()
        if acc_id in seen_ids:
            acc_id = f"{acc_id}_{idx}"
        seen_ids.add(acc_id)
        user_id = str(item.get("user_id") or "").strip()
        nickname = str(item.get("nickname") or "").strip()
        name = str(item.get("name") or nickname or (f"账号 {user_id}" if user_id else f"账号 {idx}")).strip()
        csrf = str(item.get("csrf") or "").strip()
        updated_at = str(item.get("updated_at") or "").strip()
        raw_enabled = item.get("enabled", True)
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        elif isinstance(raw_enabled, str):
            enabled = raw_enabled.strip().lower() not in {"0", "false", "no", "off"}
        else:
            enabled = bool(raw_enabled)
        raw_target = item.get("target_period_score")
        acc_target: float | None = None
        if raw_target is not None and not isinstance(raw_target, bool) and str(raw_target).strip() != "":
            try:
                parsed_t = float(raw_target)
                if parsed_t > 0:
                    acc_target = parsed_t
            except (TypeError, ValueError):
                acc_target = None
        result.append(
            CookieAccount(
                id=acc_id,
                name=name,
                music_u=music_u,
                csrf=csrf,
                user_id=user_id,
                nickname=nickname,
                updated_at=updated_at,
                enabled=enabled,
                target_period_score=acc_target,
            )
        )
    return result


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """Load configuration with precedence: env vars > YAML file > defaults."""
    resolved_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    cfg = AppConfig(config_path=resolved_path)

    if resolved_path.is_file():
        with resolved_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Config file must contain a YAML mapping: {resolved_path}")

        if isinstance(raw.get("auth"), dict):
            _update_dataclass(cfg.auth, raw["auth"])
        if isinstance(raw.get("strategy"), dict):
            strategy_data = dict(raw["strategy"])
            if "score_weights" in strategy_data:
                strategy_data["score_weights"] = _normalize_weights(strategy_data["score_weights"])
            if "multi_dimension_names" in strategy_data:
                strategy_data["multi_dimension_names"] = _normalize_dim_names(strategy_data["multi_dimension_names"])
            _update_dataclass(cfg.strategy, strategy_data)
        if isinstance(raw.get("api"), dict):
            _update_dataclass(cfg.api, raw["api"])
        if isinstance(raw.get("storage"), dict):
            _update_dataclass(cfg.storage, raw["storage"])
        if isinstance(raw.get("logging"), dict):
            _update_dataclass(cfg.logging, raw["logging"])
        if isinstance(raw.get("notify"), dict):
            _update_dataclass(cfg.notify, raw["notify"])
        if isinstance(raw.get("accounts"), list):
            cfg.accounts = _parse_accounts(raw["accounts"])
        if isinstance(raw.get("active_account_id"), str):
            cfg.active_account_id = raw["active_account_id"].strip()
        cfg.loaded_from_file = True

    if not cfg.auth.music_u and not cfg.auth.raw_cookie and cfg.active_account_id:
        active = get_active_account(cfg)
        if active is not None:
            cfg.auth.music_u = active.music_u
            if not cfg.auth.csrf:
                cfg.auth.csrf = active.csrf

    cfg.file_auth_snapshot = {
        "music_u": cfg.auth.music_u,
        "csrf": cfg.auth.csrf,
        "raw_cookie": cfg.auth.raw_cookie,
    }
    cfg.file_notify_snapshot = {
        "webhook_url": cfg.notify.webhook_url,
        "secret": cfg.notify.secret,
    }

    if cfg.auth.raw_cookie:
        parsed_u, parsed_csrf = parse_raw_cookie(cfg.auth.raw_cookie)
        if not cfg.auth.music_u and parsed_u:
            cfg.auth.music_u = parsed_u
        if not cfg.auth.csrf and parsed_csrf:
            cfg.auth.csrf = parsed_csrf

    env_cookie = os.getenv("NCM_COOKIE", "").strip()
    if env_cookie:
        cfg.auth.raw_cookie = env_cookie
        cfg.env_auth_overrides["raw_cookie"] = env_cookie
        parsed_u, parsed_csrf = parse_raw_cookie(env_cookie)
        if parsed_u:
            cfg.auth.music_u = parsed_u
            cfg.env_auth_overrides["music_u"] = parsed_u
        if parsed_csrf:
            cfg.auth.csrf = parsed_csrf
            cfg.env_auth_overrides["csrf"] = parsed_csrf

    env_music_u = os.getenv("NCM_MUSIC_U", "").strip()
    if env_music_u:
        cfg.auth.music_u = env_music_u
        cfg.env_auth_overrides["music_u"] = env_music_u

    env_csrf = os.getenv("NCM_CSRF", "").strip()
    if env_csrf:
        cfg.auth.csrf = env_csrf
        cfg.env_auth_overrides["csrf"] = env_csrf

    if (v := os.getenv("NCM_AUTO_REFRESH")) is not None and v.strip() != "":
        cfg.auth.auto_refresh = _parse_bool(v)
    if (v := os.getenv("NCM_ENABLE_EXTRA")) is not None and v.strip() != "":
        cfg.strategy.enable_extra = _parse_bool(v)
    if (v := os.getenv("NCM_EXTRA_LIMIT")) is not None and v.strip() != "":
        cfg.strategy.extra_daily_limit = int(v)
    if (v := os.getenv("NCM_BASE_LIMIT")) is not None and v.strip() != "":
        cfg.strategy.base_daily_limit = int(v)
    if (v := os.getenv("NCM_SCORE_MIN")) is not None and v.strip() != "":
        cfg.strategy.score_min = int(v)
    if (v := os.getenv("NCM_SCORE_MAX")) is not None and v.strip() != "":
        cfg.strategy.score_max = int(v)
    if (v := os.getenv("NCM_DELAY_MIN")) is not None and v.strip() != "":
        cfg.strategy.delay_min_sec = float(v)
    if (v := os.getenv("NCM_DELAY_MAX")) is not None and v.strip() != "":
        cfg.strategy.delay_max_sec = float(v)
    if (v := os.getenv("NCM_FIRST_DELAY")) is not None and v.strip() != "":
        cfg.strategy.first_delay_enabled = _parse_bool(v)
    if (v := os.getenv("NCM_STARTUP_JITTER_MAX")) is not None and v.strip() != "":
        cfg.strategy.startup_jitter_max_sec = float(v)
    if (v := os.getenv("NCM_RISK_COOLDOWN_HOURS")) is not None and v.strip() != "":
        cfg.strategy.risk_cooldown_hours = float(v)
    if (v := os.getenv("NCM_DRY_RUN")) is not None and v.strip() != "":
        cfg.strategy.dry_run = _parse_bool(v)
    if (v := os.getenv("NCM_RANDOM_SKIP")) is not None and v.strip() != "":
        cfg.strategy.random_skip_enabled = _parse_bool(v)
    if (v := os.getenv("NCM_RANDOM_SKIP_PROB")) is not None and v.strip() != "":
        cfg.strategy.random_skip_prob = float(v)
    if (v := os.getenv("NCM_MAX_SKIP_PER_WEEK")) is not None and v.strip() != "":
        cfg.strategy.max_skip_days_per_week = int(v)
    if (v := os.getenv("NCM_TARGET_PERIOD_SCORE")) is not None and v.strip() != "":
        cfg.strategy.target_period_score = float(v)
    if (v := os.getenv("NCM_ENABLE_MULTI_DIM")) is not None and v.strip() != "":
        cfg.strategy.enable_multi_dimension = _parse_bool(v)
    if (v := os.getenv("NCM_MULTI_DIM_PROB")) is not None and v.strip() != "":
        cfg.strategy.multi_dim_prob = float(v)
    if (v := os.getenv("NCM_LOG_LEVEL")) is not None and v.strip() != "":
        cfg.logging.level = v.strip().upper()
    if (v := os.getenv("NCM_NOTIFY_ENABLED")) is not None and v.strip() != "":
        cfg.notify.enabled = _parse_bool(v)
    if (v := os.getenv("NCM_NOTIFY_CHANNEL")) is not None and v.strip() != "":
        cfg.notify.channel_type = v.strip().lower()
    if (v := os.getenv("NCM_NOTIFY_WEBHOOK")) is not None and v.strip() != "":
        cfg.notify.webhook_url = v.strip()
        cfg.env_notify_overrides["webhook_url"] = v.strip()
    if (v := os.getenv("NCM_NOTIFY_SECRET")) is not None and v.strip() != "":
        cfg.notify.secret = v.strip()
        cfg.env_notify_overrides["secret"] = v.strip()

    return cfg
