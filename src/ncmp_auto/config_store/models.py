"""Configuration dataclasses, raw Cookie parsing, account scope resolution, and account CRUD."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("config/setting.yaml")
_CST = timezone(timedelta(hours=8))


def _now_cst_str() -> str:
    return datetime.now(tz=_CST).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class CookieAccount:
    id: str
    name: str
    music_u: str
    csrf: str = ""
    user_id: str = ""
    nickname: str = ""
    updated_at: str = ""
    enabled: bool = True
    target_period_score: float | None = None


@dataclass
class NotifyConfig:
    enabled: bool = False
    channel_type: str = "generic"  # generic | feishu | dingtalk | wecom | pushplus | serverchan | windows
    webhook_url: str = ""
    secret: str = ""
    on_auth_expired: bool = True
    on_risk_control: bool = True
    on_needs_verify: bool = True
    on_partial_or_fail: bool = True
    on_success_summary: bool = False
    cooldown_minutes: float = 30.0
    timeout_sec: int = 10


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
    random_skip_enabled: bool = False
    random_skip_prob: float = 0.15
    max_skip_days_per_week: int = 2
    target_period_score: float = 340.0
    enable_multi_dimension: bool = True
    multi_dim_prob: float = 0.0
    multi_dimension_names: list[str] = field(default_factory=lambda: ["词曲", "编曲", "演唱"])
    multi_dim_extra_delay_min_sec: float = 4.0
    multi_dim_extra_delay_max_sec: float = 11.0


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


@dataclass(frozen=True)
class AccountScope:
    """Unified account-isolation scope shared across GUI calendar, storage, and runner."""

    is_multi_account: bool
    account_id: str
    user_id: str
    plan_scope: str | None
    record_user_id: str | None
    strict_empty: bool
    legacy_plan_scopes: tuple[str, ...] = ()


@dataclass
class AppConfig:
    auth: AuthConfig = field(default_factory=AuthConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    accounts: list[CookieAccount] = field(default_factory=list)
    active_account_id: str = ""
    config_path: Path = DEFAULT_CONFIG_PATH
    loaded_from_file: bool = False
    env_auth_overrides: dict[str, str] = field(default_factory=dict)
    file_auth_snapshot: dict[str, str] = field(default_factory=dict)
    env_notify_overrides: dict[str, str] = field(default_factory=dict)
    file_notify_snapshot: dict[str, str] = field(default_factory=dict)


def resolve_effective_target_score(
    cfg: AppConfig,
    account: CookieAccount | None = None,
) -> float:
    """Return the account-specific target score when set, else the global strategy target."""
    acc = account if account is not None else get_active_account(cfg)
    if acc is not None and acc.target_period_score is not None:
        val = float(acc.target_period_score)
        if val > 0:
            return val
    return max(1.0, float(cfg.strategy.target_period_score))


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


def resolve_account_scope(
    cfg: AppConfig,
    account: CookieAccount | None = None,
) -> AccountScope:
    """Resolve consistent calendar, history, and cooldown scope for an account."""
    active = account if account is not None else get_active_account(cfg)
    is_multi = len(cfg.accounts) > 1
    if active is None:
        return AccountScope(
            is_multi_account=is_multi,
            account_id="",
            user_id="",
            plan_scope=None,
            record_user_id=None,
            strict_empty=is_multi,
            legacy_plan_scopes=(),
        )
    uid = (active.user_id or "").strip()
    acc_id = (active.id or "").strip()
    if is_multi:
        plan_scope: str | None = acc_id or uid or "unassigned"
        legacy: tuple[str, ...] = (uid,) if (uid and uid != plan_scope) else ()
        return AccountScope(
            is_multi_account=True,
            account_id=acc_id,
            user_id=uid,
            plan_scope=plan_scope,
            record_user_id=uid or None,
            strict_empty=not bool(uid),
            legacy_plan_scopes=legacy,
        )
    return AccountScope(
        is_multi_account=False,
        account_id=acc_id,
        user_id=uid,
        plan_scope=None,
        record_user_id=uid or None,
        strict_empty=False,
        legacy_plan_scopes=(),
    )


def find_cookie_account(cfg: AppConfig, identifier: str) -> CookieAccount | None:
    """Find a saved account by id, user_id, name, or nickname."""
    target = (identifier or "").strip()
    if not target:
        return None
    for attr in ("id", "user_id", "name", "nickname"):
        for acc in cfg.accounts:
            val = getattr(acc, attr, "")
            if val and val == target:
                return acc
    lower = target.lower()
    for attr in ("id", "user_id", "name", "nickname"):
        for acc in cfg.accounts:
            val = getattr(acc, attr, "")
            if val and val.strip().lower() == lower:
                return acc
    return None


def get_active_account(cfg: AppConfig) -> CookieAccount | None:
    """Return the currently active CookieAccount if it exists in cfg.accounts."""
    if cfg.active_account_id:
        for acc in cfg.accounts:
            if acc.id == cfg.active_account_id:
                return acc
    if cfg.auth.music_u:
        for acc in cfg.accounts:
            if acc.music_u == cfg.auth.music_u:
                return acc
    return None


def _is_generic_account_name(name: str) -> bool:
    s = (name or "").strip()
    return (not s) or s == "默认账号" or s.startswith("账号 ")


def upsert_cookie_account(
    cfg: AppConfig,
    *,
    music_u: str,
    csrf: str = "",
    name: str = "",
    user_id: str = "",
    nickname: str = "",
    account_id: str = "",
    set_active: bool = True,
) -> CookieAccount:
    """Insert or update a CookieAccount in cfg.accounts and optionally activate it."""
    clean_u = (music_u or "").strip()
    if not clean_u:
        raise ValueError("MUSIC_U 不能为空")
    clean_csrf = (csrf or "").strip()
    clean_name = (name or "").strip()
    clean_uid = (user_id or "").strip()
    clean_nick = (nickname or "").strip()
    clean_id = (account_id or "").strip()

    matched: CookieAccount | None = None
    if clean_id:
        for acc in cfg.accounts:
            if acc.id == clean_id:
                matched = acc
                break
    if matched is None and clean_uid:
        for acc in cfg.accounts:
            if acc.user_id and acc.user_id == clean_uid:
                matched = acc
                break
    if matched is None:
        for acc in cfg.accounts:
            if acc.music_u == clean_u:
                matched = acc
                break

    ts = _now_cst_str()
    if matched is not None:
        matched.music_u = clean_u
        if clean_csrf or not matched.csrf:
            matched.csrf = clean_csrf
        if clean_uid:
            matched.user_id = clean_uid
        if clean_nick:
            matched.nickname = clean_nick
        if clean_name:
            matched.name = clean_name
        elif clean_nick and _is_generic_account_name(matched.name):
            matched.name = clean_nick
        matched.updated_at = ts
        acc_obj = matched
    else:
        existing_ids = {a.id for a in cfg.accounts}
        base_id = clean_id or clean_uid or f"acc_{secrets.token_hex(4)}"
        new_id = base_id
        suffix = 2
        while new_id in existing_ids:
            new_id = f"{base_id}_{suffix}"
            suffix += 1
        label = clean_name or clean_nick or (f"账号 {clean_uid}" if clean_uid else f"账号 {len(cfg.accounts) + 1}")
        acc_obj = CookieAccount(
            id=new_id,
            name=label,
            music_u=clean_u,
            csrf=clean_csrf,
            user_id=clean_uid,
            nickname=clean_nick,
            updated_at=ts,
        )
        cfg.accounts.append(acc_obj)

    if set_active:
        cfg.active_account_id = acc_obj.id
        cfg.auth.music_u = acc_obj.music_u
        cfg.auth.csrf = acc_obj.csrf
        cfg.auth.raw_cookie = ""
    return acc_obj


def switch_cookie_account(cfg: AppConfig, identifier: str) -> CookieAccount:
    """Switch active account credentials in cfg to the matched CookieAccount."""
    acc = find_cookie_account(cfg, identifier)
    if acc is None:
        raise KeyError(f"未找到账号: {identifier}")
    cfg.active_account_id = acc.id
    cfg.auth.music_u = acc.music_u
    cfg.auth.csrf = acc.csrf
    cfg.auth.raw_cookie = ""
    return acc


def rename_cookie_account(cfg: AppConfig, identifier: str, new_name: str) -> CookieAccount:
    """Rename a saved account's remark label."""
    clean = (new_name or "").strip()
    if not clean:
        raise ValueError("备注名不能为空")
    acc = find_cookie_account(cfg, identifier)
    if acc is None:
        raise KeyError(f"未找到账号: {identifier}")
    acc.name = clean
    acc.updated_at = _now_cst_str()
    return acc


def delete_cookie_account(cfg: AppConfig, identifier: str) -> bool:
    """Remove a saved account; falls back to the next account if deleting the active one."""
    acc = find_cookie_account(cfg, identifier)
    if acc is None:
        return False
    was_active = cfg.active_account_id == acc.id or (
        bool(cfg.auth.music_u) and cfg.auth.music_u == acc.music_u
    )
    cfg.accounts = [a for a in cfg.accounts if a.id != acc.id]
    if was_active:
        if cfg.accounts:
            nxt = cfg.accounts[0]
            cfg.active_account_id = nxt.id
            cfg.auth.music_u = nxt.music_u
            cfg.auth.csrf = nxt.csrf
            cfg.auth.raw_cookie = ""
        else:
            cfg.active_account_id = ""
            cfg.auth.music_u = ""
            cfg.auth.csrf = ""
            cfg.auth.raw_cookie = ""
    return True
