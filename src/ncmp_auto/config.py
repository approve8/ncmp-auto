"""Layered configuration loading (env vars > YAML file > defaults) and cookie persistence."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path("config/setting.yaml")


@dataclass
class AuthConfig:
    music_u: str = ""
    csrf: str = ""
    raw_cookie: str = ""
    auto_refresh: bool = False
    refresh_interval_hours: float = 72.0


@dataclass
class StrategyConfig:
    enable_extra: bool = True
    base_daily_limit: int = 5
    extra_daily_limit: int = 15
    score_min: int = 3
    score_max: int = 5
    score_weights: list[float] | None = None
    delay_min_sec: float = 20.0
    delay_max_sec: float = 38.0
    first_delay_enabled: bool = True
    long_pause_prob: float = 0.20
    long_pause_min_sec: float = 12.0
    long_pause_max_sec: float = 35.0
    max_consecutive_same_score: int = 3
    shuffle_works: bool = True
    startup_jitter_max_sec: float = 0.0
    max_consecutive_failures: int = 2
    risk_cooldown_hours: float = 12.0
    tags: list[str] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)
    comment: str = ""
    sync_yun_circle: bool = False
    dry_run: bool = False


@dataclass
class ApiConfig:
    account_url: str = "https://music.163.com/weapi/w/nuser/account/get"
    refresh_url: str = "https://music.163.com/weapi/login/token/refresh"
    qr_key_url: str = "https://music.163.com/weapi/login/qrcode/unikey"
    qr_check_url: str = "https://music.163.com/weapi/login/qrcode/client/login"
    daily_task_url: str = "https://interface.music.163.com/weapi/music/partner/daily/task/get"
    extra_task_url: str = "https://interface.music.163.com/api/music/partner/extra/wait/evaluate/work/list"
    partner_home_url: str = "https://interface.music.163.com/weapi/music/partner/home/get"
    interact_report_url: str = "https://interface.music.163.com/weapi/partner/resource/interact/report"
    evaluate_url: str = "https://interface.music.163.com/weapi/music/partner/work/evaluate"
    timeout_sec: int = 15
    retries: int = 2
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )


@dataclass
class StorageConfig:
    data_dir: str = "data"


@dataclass
class LoggingConfig:
    level: str = "INFO"
    log_dir: str = "logs"
    log_file: str = "ncmp_auto.log"
    max_bytes: int = 2 * 1024 * 1024
    backup_count: int = 5


@dataclass
class AppConfig:
    auth: AuthConfig = field(default_factory=AuthConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    config_path: Path = DEFAULT_CONFIG_PATH
    loaded_from_file: bool = False


def parse_raw_cookie(raw_cookie: str) -> tuple[str, str]:
    """Extract MUSIC_U and __csrf values from a raw Cookie header string."""
    music_u = ""
    csrf = ""
    for part in raw_cookie.split(";"):
        item = part.strip()
        if not item or "=" not in item:
            continue
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "MUSIC_U" and value:
            music_u = value
        elif key == "__csrf" and value:
            csrf = value
    return music_u, csrf


def mask_secret(value: str, prefix: int = 4, suffix: int = 4) -> str:
    """Return a masked representation of a secret so plaintext tokens are never logged."""
    if not value:
        return "(empty)"
    if len(value) <= prefix + suffix:
        return "*" * len(value)
    return f"{value[:prefix]}...{value[-suffix:]}"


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
            _update_dataclass(cfg.strategy, strategy_data)
        if isinstance(raw.get("api"), dict):
            _update_dataclass(cfg.api, raw["api"])
        if isinstance(raw.get("storage"), dict):
            _update_dataclass(cfg.storage, raw["storage"])
        if isinstance(raw.get("logging"), dict):
            _update_dataclass(cfg.logging, raw["logging"])
        cfg.loaded_from_file = True

    # Expand raw_cookie from YAML if explicit keys are missing.
    if cfg.auth.raw_cookie:
        parsed_u, parsed_csrf = parse_raw_cookie(cfg.auth.raw_cookie)
        if not cfg.auth.music_u and parsed_u:
            cfg.auth.music_u = parsed_u
        if not cfg.auth.csrf and parsed_csrf:
            cfg.auth.csrf = parsed_csrf

    # Apply environment variable overrides (highest precedence).
    env_cookie = os.getenv("NCM_COOKIE", "").strip()
    if env_cookie:
        cfg.auth.raw_cookie = env_cookie
        parsed_u, parsed_csrf = parse_raw_cookie(env_cookie)
        if parsed_u:
            cfg.auth.music_u = parsed_u
        if parsed_csrf:
            cfg.auth.csrf = parsed_csrf

    env_music_u = os.getenv("NCM_MUSIC_U", "").strip()
    if env_music_u:
        cfg.auth.music_u = env_music_u

    env_csrf = os.getenv("NCM_CSRF", "").strip()
    if env_csrf:
        cfg.auth.csrf = env_csrf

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
    if (v := os.getenv("NCM_LOG_LEVEL")) is not None and v.strip() != "":
        cfg.logging.level = v.strip().upper()

    return cfg


def save_cookies(config_path: Path, music_u: str, csrf: str) -> None:
    """Persist updated MUSIC_U and __csrf into YAML config while preserving other keys."""
    data: dict[str, Any] = {}
    if config_path.is_file():
        with config_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
        if isinstance(loaded, dict):
            data = loaded
    else:
        defaults = AppConfig(config_path=config_path)
        data = {
            "auth": asdict(defaults.auth),
            "strategy": asdict(defaults.strategy),
            "api": asdict(defaults.api),
            "storage": asdict(defaults.storage),
            "logging": asdict(defaults.logging),
        }

    auth_section = data.get("auth")
    if not isinstance(auth_section, dict):
        auth_section = {}
        data["auth"] = auth_section
    auth_section["music_u"] = music_u
    auth_section["csrf"] = csrf
    # Clear raw_cookie when explicitly updating structured keys to avoid stale overrides.
    if "raw_cookie" in auth_section:
        auth_section["raw_cookie"] = ""

    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)


def save_app_config(cfg: AppConfig) -> None:
    """Serialize all AppConfig sections to cfg.config_path while preserving unknown YAML keys."""
    data: dict[str, Any] = {}
    if cfg.config_path.is_file():
        with cfg.config_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
        if isinstance(loaded, dict):
            data = loaded

    for section_name, section_obj in (
        ("auth", cfg.auth),
        ("strategy", cfg.strategy),
        ("api", cfg.api),
        ("storage", cfg.storage),
        ("logging", cfg.logging),
    ):
        existing = data.get(section_name)
        merged = dict(existing) if isinstance(existing, dict) else {}
        merged.update(asdict(section_obj))
        data[section_name] = merged

    cfg.config_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg.config_path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)
    cfg.loaded_from_file = True

