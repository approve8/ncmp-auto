"""Atomic YAML configuration and Cookie persistence preserving unknown YAML keys."""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from .loader import _parse_accounts
from .models import AppConfig, upsert_cookie_account


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 text via a same-directory temp file and `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        for attempt in range(3):
            try:
                os.replace(tmp_path, path)
                tmp_path = ""
                return
            except PermissionError:
                if attempt >= 2:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def save_cookies(
    config_path: Path,
    music_u: str,
    csrf: str,
    *,
    account_id: str = "",
    name: str = "",
    user_id: str = "",
    nickname: str = "",
) -> None:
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
            "notify": asdict(defaults.notify),
        }

    auth_section = data.get("auth")
    if not isinstance(auth_section, dict):
        auth_section = {}
        data["auth"] = auth_section
    auth_section["music_u"] = music_u
    auth_section["csrf"] = csrf
    if "raw_cookie" in auth_section:
        auth_section["raw_cookie"] = ""

    has_meta = any((account_id, name, user_id, nickname))
    has_accounts = isinstance(data.get("accounts"), list)
    if (has_meta or has_accounts) and (music_u or "").strip():
        temp_cfg = AppConfig(
            accounts=_parse_accounts(data.get("accounts")),
            active_account_id=str(data.get("active_account_id") or "").strip(),
        )
        upsert_cookie_account(
            temp_cfg,
            music_u=music_u,
            csrf=csrf,
            name=name,
            user_id=user_id,
            nickname=nickname,
            account_id=account_id,
            set_active=True,
        )
        data["active_account_id"] = temp_cfg.active_account_id
        data["accounts"] = [asdict(a) for a in temp_cfg.accounts]

    atomic_write_text(config_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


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
        ("notify", cfg.notify),
    ):
        existing = data.get(section_name)
        merged = dict(existing) if isinstance(existing, dict) else {}
        section_dict = asdict(section_obj)
        if section_name == "auth" and cfg.env_auth_overrides:
            for key, env_val in cfg.env_auth_overrides.items():
                if section_dict.get(key) == env_val:
                    section_dict[key] = cfg.file_auth_snapshot.get(key, "")
        elif section_name == "notify" and cfg.env_notify_overrides:
            for key, env_val in cfg.env_notify_overrides.items():
                if section_dict.get(key) == env_val:
                    section_dict[key] = cfg.file_notify_snapshot.get(key, "")
        merged.update(section_dict)
        data[section_name] = merged

    if cfg.accounts or "accounts" in data:
        env_music_u = cfg.env_auth_overrides.get("music_u", "")
        persisted_accounts = [
            asdict(a)
            for a in cfg.accounts
            if not (env_music_u and a.music_u == env_music_u)
        ]
        if len(persisted_accounts) != len(cfg.accounts):
            data["active_account_id"] = persisted_accounts[0]["id"] if persisted_accounts else ""
        else:
            data["active_account_id"] = cfg.active_account_id
        data["accounts"] = persisted_accounts

    atomic_write_text(cfg.config_path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    cfg.loaded_from_file = True
