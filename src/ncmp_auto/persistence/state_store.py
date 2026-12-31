"""Locked, schema-validated, rolling-backed-up `state.json` manager."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, TypeVar

from ..config import atomic_write_text
from ..locks import FileLockTimeoutError, file_lock
from ..logger import CST
from .models import (
    StateCorruptedError,
    StateLockError,
    StatePermissionError,
    StateSchemaError,
    StorageError,
    file_sig,
    get_week_id,
    is_valid_number,
    now_cst,
)

_T = TypeVar("_T")
_UNSET = object()


def _validate_state_schema(
    data: Any,
    path: Path,
    *,
    backup_available: bool | Callable[[], bool] = False,
) -> dict[str, Any]:
    def _backup_ok() -> bool:
        return bool(backup_available()) if callable(backup_available) else bool(backup_available)

    if not isinstance(data, dict):
        raise StateSchemaError(
            f"状态文件根节点必须为 JSON 对象（实际为 {type(data).__name__}）: {path}",
            backup_available=_backup_ok(),
        )
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        raise StateSchemaError(
            f"状态文件缺少有效的 accounts 对象字段: {path}",
            backup_available=_backup_ok(),
        )
    for key in ("calendar_plan", "skipped_days", "account_calendar_plans", "account_skipped_days", "period_anchor"):
        if key in data and data[key] is not None and not isinstance(data[key], dict):
            raise StateSchemaError(
                f"状态文件字段 `{key}` 结构异常（应为对象）: {path}",
                backup_available=_backup_ok(),
            )
    return data


class StateStore:
    """Manages `state.json` with cross-process locking, rolling backup, and typed errors."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.state_path = self.data_dir / "state.json"
        self.backup_state_path = self.data_dir / "state.json.bak"
        self.state_lock_path = self.data_dir / "state.json.lock"
        self._state_sig: tuple[int, int, int] | None = None
        self._state_cache: dict[str, Any] | None = None
        self.mutation_seq: int = 0

    def _load_json_file_strict(self, path: Path) -> dict[str, Any]:
        is_backup = path == self.backup_state_path
        backup_fn: bool | Callable[[], bool] = False if is_backup else self.has_valid_backup
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise
        except PermissionError as exc:
            backup_ok = False if is_backup else self.has_valid_backup()
            raise StatePermissionError(
                f"无权限读取状态文件: {path}（{exc}）",
                backup_available=backup_ok,
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            backup_ok = False if is_backup else self.has_valid_backup()
            raise StateCorruptedError(
                f"状态文件 JSON 已损坏，无法解析: {path}（{exc}）",
                backup_available=backup_ok,
            ) from exc
        return _validate_state_schema(data, path, backup_available=backup_fn)

    def has_valid_backup(self) -> bool:
        if not self.backup_state_path.is_file():
            return False
        try:
            with self.backup_state_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            _validate_state_schema(data, self.backup_state_path, backup_available=False)
            return True
        except Exception:
            return False

    def _write_backup_if_current_valid_unlocked(self, pre_validated_current: Any = _UNSET) -> None:
        if pre_validated_current is not _UNSET:
            if pre_validated_current is None:
                return
            atomic_write_text(
                self.backup_state_path,
                json.dumps(pre_validated_current, ensure_ascii=False, indent=2),
            )
            return
        if not self.state_path.is_file():
            return
        try:
            current = self._load_json_file_strict(self.state_path)
        except StorageError:
            return
        atomic_write_text(self.backup_state_path, json.dumps(current, ensure_ascii=False, indent=2))

    def read_state(self, *, force_reload: bool = False) -> dict[str, Any]:
        if not force_reload:
            sig = file_sig(self.state_path)
            if sig is not None and sig == self._state_sig and self._state_cache is not None:
                return self._state_cache
        try:
            data = self._load_json_file_strict(self.state_path)
        except FileNotFoundError:
            self._state_sig = None
            self._state_cache = {"accounts": {}}
            return self._state_cache
        except PermissionError as exc:
            raise StatePermissionError(
                f"无权限访问状态文件: {self.state_path}（{exc}）",
                backup_available=self.has_valid_backup(),
            ) from exc

        self._state_sig = file_sig(self.state_path)
        self._state_cache = data
        return data

    def load_state(self) -> dict[str, Any]:
        return copy.deepcopy(self.read_state())

    def _save_state_unlocked(self, state: dict[str, Any], *, pre_validated_current: Any = _UNSET) -> None:
        _validate_state_schema(state, self.state_path, backup_available=self.has_valid_backup)
        self._write_backup_if_current_valid_unlocked(pre_validated_current)
        try:
            atomic_write_text(self.state_path, json.dumps(state, ensure_ascii=False, indent=2))
        except PermissionError as exc:
            raise StatePermissionError(
                f"无权限写入状态文件: {self.state_path}（{exc}）",
                backup_available=self.has_valid_backup(),
            ) from exc
        self._state_cache = copy.deepcopy(state)
        self._state_sig = file_sig(self.state_path)
        self.mutation_seq += 1

    def save_state(self, state: dict[str, Any]) -> None:
        _validate_state_schema(state, self.state_path, backup_available=self.has_valid_backup)
        try:
            with file_lock(self.state_lock_path):
                self._save_state_unlocked(state)
        except FileLockTimeoutError as exc:
            raise StateLockError(str(exc), backup_available=self.has_valid_backup()) from exc

    def mutate_state(self, mutator: Callable[[dict[str, Any]], _T]) -> _T:
        try:
            with file_lock(self.state_lock_path):
                had_file = self.state_path.is_file()
                current = self.read_state(force_reload=True)
                state = copy.deepcopy(current)
                result = mutator(state)
                self._save_state_unlocked(state, pre_validated_current=current if had_file else None)
                return result
        except FileLockTimeoutError as exc:
            raise StateLockError(str(exc), backup_available=self.has_valid_backup()) from exc

    def _quarantine_corrupted_state_unlocked(self) -> Path | None:
        if not self.state_path.exists():
            return None
        stamp = now_cst().strftime("%Y%m%d_%H%M%S")
        candidate = self.data_dir / f"state.json.corrupt.{stamp}"
        counter = 1
        while candidate.exists():
            candidate = self.data_dir / f"state.json.corrupt.{stamp}_{counter}"
            counter += 1
        self.state_path.replace(candidate)
        self._state_sig = None
        self._state_cache = None
        return candidate

    def recover_state_from_backup(self) -> Path | None:
        try:
            with file_lock(self.state_lock_path):
                if not self.has_valid_backup():
                    raise StateCorruptedError("未找到可用的有效备份文件 `state.json.bak`。", backup_available=False)
                backup_data = self._load_json_file_strict(self.backup_state_path)
                archived = self._quarantine_corrupted_state_unlocked()
                atomic_write_text(self.state_path, json.dumps(backup_data, ensure_ascii=False, indent=2))
                self._state_cache = copy.deepcopy(backup_data)
                self._state_sig = file_sig(self.state_path)
                self.mutation_seq += 1
                return archived
        except FileLockTimeoutError as exc:
            raise StateLockError(str(exc), backup_available=self.has_valid_backup()) from exc

    def reset_corrupted_state(self) -> Path | None:
        try:
            with file_lock(self.state_lock_path):
                archived = self._quarantine_corrupted_state_unlocked()
                clean: dict[str, Any] = {"accounts": {}}
                atomic_write_text(self.state_path, json.dumps(clean, ensure_ascii=False, indent=2))
                self._state_cache = copy.deepcopy(clean)
                self._state_sig = file_sig(self.state_path)
                self.mutation_seq += 1
                return archived
        except FileLockTimeoutError as exc:
            raise StateLockError(str(exc), backup_available=self.has_valid_backup()) from exc

    def update_account_state(
        self,
        user_id: str,
        nickname: str,
        *,
        last_run_cst: str | None = None,
        last_refresh_cst: str | None = None,
        last_weekly_score: float | None = None,
        last_period_score: float | None = None,
        last_period_index: int | None = None,
        last_week_in_period: int | None = None,
        score_week_id: str | None = None,
        sample_date_cst: str | None = None,
        increment_date: str | None = None,
        increment_kind: str | None = None,
    ) -> None:
        key = user_id or "default"

        def _apply(state: dict[str, Any]) -> None:
            account = state["accounts"].setdefault(
                key,
                {
                    "nickname": nickname,
                    "last_run_cst": "",
                    "last_refresh_cst": "",
                    "last_weekly_score": None,
                    "daily_counts": {},
                },
            )
            if nickname:
                account["nickname"] = nickname
            if last_run_cst is not None:
                account["last_run_cst"] = last_run_cst
            if last_refresh_cst is not None:
                account["last_refresh_cst"] = last_refresh_cst
            if last_weekly_score is not None:
                account["last_weekly_score"] = last_weekly_score
            if last_period_score is not None:
                account["last_period_score"] = last_period_score
            if last_period_index is not None:
                account["last_period_index"] = int(last_period_index)
            if last_week_in_period is not None:
                account["last_week_in_period"] = int(last_week_in_period)

            if last_weekly_score is not None or last_period_score is not None:
                snap_week = (score_week_id or "").strip() or get_week_id()
                if last_weekly_score is not None:
                    account["last_weekly_score_week_id"] = snap_week
                snapshots = account.setdefault("weekly_score_snapshots", {})
                if not isinstance(snapshots, dict):
                    snapshots = {}
                    account["weekly_score_snapshots"] = snapshots
                snap = dict(snapshots.get(snap_week)) if isinstance(snapshots.get(snap_week), dict) else {}
                snap["week_id"] = snap_week
                if last_weekly_score is not None:
                    snap["weekly_score"] = float(last_weekly_score)
                if last_period_score is not None:
                    snap["period_score"] = float(last_period_score)
                if last_period_index is not None:
                    snap["period_index"] = int(last_period_index)
                if last_week_in_period is not None:
                    snap["week_in_period"] = int(last_week_in_period)
                snap["updated_at_cst"] = now_cst().strftime("%Y-%m-%d %H:%M:%S")
                snapshots[snap_week] = snap

            if last_period_score is not None:
                s_date = (sample_date_cst or "").strip() or now_cst().strftime("%Y-%m-%d")
                p_idx_val = (
                    int(last_period_index)
                    if last_period_index is not None
                    else (
                        account.get("last_period_index")
                        if type(account.get("last_period_index")) is int
                        else None
                    )
                )
                raw_samples = account.get("period_score_samples")
                samples: list[dict[str, Any]] = (
                    [dict(s) for s in raw_samples if isinstance(s, dict) and s.get("date")]
                    if isinstance(raw_samples, list)
                    else []
                )
                # Deduplicate by (period_index, date) and keep latest synced score
                samples = [
                    s
                    for s in samples
                    if not (s.get("date") == s_date and s.get("period_index") == p_idx_val)
                ]
                samples.append(
                    {
                        "date": s_date,
                        "period_index": p_idx_val,
                        "score": float(last_period_score),
                    }
                )
                samples.sort(key=lambda s: str(s.get("date") or ""))
                account["period_score_samples"] = samples[-40:]

            if increment_date and increment_kind in {"base", "extra"}:
                daily = account.setdefault("daily_counts", {})
                bucket = daily.setdefault(increment_date, {"base": 0, "extra": 0})
                bucket[increment_kind] = int(bucket.get(increment_kind, 0)) + 1
                if len(daily) > 200:
                    for old_key in sorted(daily.keys())[:-180]:
                        daily.pop(old_key, None)

        self.mutate_state(_apply)

    def get_account_period_score(self, user_id: str | None = None) -> tuple[float | None, int | None]:
        clean_uid = (user_id or "").strip()
        if not clean_uid:
            return None, None
        acc = self.read_state().get("accounts", {}).get(clean_uid)
        if not isinstance(acc, dict):
            return None, None
        raw_score = acc.get("last_period_score")
        score = float(raw_score) if is_valid_number(raw_score) else None
        raw_period = acc.get("last_period_index")
        period = raw_period if type(raw_period) is int and raw_period >= 1 else None
        return score, period

    def get_period_score_samples(
        self,
        user_id: str | None,
        *,
        period_index: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return chronological official period score samples for one account (empty if absent)."""
        clean_uid = (user_id or "").strip()
        if not clean_uid:
            return []
        acc = self.read_state().get("accounts", {}).get(clean_uid)
        if not isinstance(acc, dict):
            return []
        raw_samples = acc.get("period_score_samples")
        if not isinstance(raw_samples, list):
            return []
        result: list[dict[str, Any]] = []
        for item in raw_samples:
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date") or "").strip()
            raw_sc = item.get("score")
            if not d_str or not is_valid_number(raw_sc):
                continue
            raw_p = item.get("period_index")
            p_val = raw_p if type(raw_p) is int and raw_p >= 1 else None
            if period_index is not None and p_val != period_index:
                continue
            result.append({"date": d_str, "period_index": p_val, "score": float(raw_sc)})
        result.sort(key=lambda s: s["date"])
        return result

    def get_account_weekly_score_for_week(self, user_id: str | None, week_id: str) -> float | None:
        clean_uid = (user_id or "").strip()
        if not clean_uid:
            return None
        acc = self.read_state().get("accounts", {}).get(clean_uid)
        if not isinstance(acc, dict):
            return None
        snaps = acc.get("weekly_score_snapshots")
        if isinstance(snaps, dict):
            entry = snaps.get(week_id)
            if isinstance(entry, dict) and is_valid_number(entry.get("weekly_score")):
                return float(entry["weekly_score"])
            return None
        if acc.get("last_weekly_score_week_id") == week_id and is_valid_number(acc.get("last_weekly_score")):
            return float(acc["last_weekly_score"])
        return None

    def get_today_counts(self, user_id: str, today_cst: str) -> tuple[int, int]:
        key = user_id or "default"
        account = self.read_state()["accounts"].get(key, {})
        bucket = (account.get("daily_counts") or {}).get(today_cst, {})
        return int(bucket.get("base", 0)), int(bucket.get("extra", 0))

    def set_risk_cooldown(self, user_id: str, nickname: str, hours: float, reason: str) -> str:
        if hours <= 0:
            return ""
        until_cst = (now_cst() + timedelta(hours=float(hours))).strftime("%Y-%m-%d %H:%M:%S")
        key = user_id or "default"

        def _apply(state: dict[str, Any]) -> None:
            account = state["accounts"].setdefault(
                key,
                {
                    "nickname": nickname,
                    "last_run_cst": "",
                    "last_refresh_cst": "",
                    "last_weekly_score": None,
                    "daily_counts": {},
                },
            )
            if nickname:
                account["nickname"] = nickname
            account["risk_cooldown_until_cst"] = until_cst
            account["last_risk_reason"] = reason

        self.mutate_state(_apply)
        return until_cst

    def get_active_risk_cooldown(
        self,
        user_id: str | None = None,
        *,
        strict_empty: bool = False,
    ) -> tuple[str, str, str] | None:
        clean_uid = (user_id or "").strip()
        if not clean_uid:
            if strict_empty:
                return None
            return self.get_any_active_risk_cooldown()
        account = self.read_state().get("accounts", {}).get(clean_uid)
        if not isinstance(account, dict):
            return None
        until_str = str(account.get("risk_cooldown_until_cst") or "").strip()
        if not until_str:
            return None
        try:
            until_dt = datetime.strptime(until_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
        except ValueError:
            return None
        if until_dt > now_cst():
            return clean_uid, until_str, str(account.get("last_risk_reason") or "")
        return None

    def get_any_active_risk_cooldown(self) -> tuple[str, str, str] | None:
        state = self.read_state()
        current = now_cst()
        for uid, account in state.get("accounts", {}).items():
            if not isinstance(account, dict):
                continue
            until_str = str(account.get("risk_cooldown_until_cst") or "").strip()
            if not until_str:
                continue
            try:
                until_dt = datetime.strptime(until_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
            except ValueError:
                continue
            if until_dt > current:
                return uid, until_str, str(account.get("last_risk_reason") or "")
        return None

    def clear_risk_cooldown(self, user_id: str | None = None) -> None:
        def _apply(state: dict[str, Any]) -> None:
            accounts = state.get("accounts", {})
            targets = [user_id] if user_id is not None else list(accounts.keys())
            for key in targets:
                acc = accounts.get(key)
                if isinstance(acc, dict):
                    acc.pop("risk_cooldown_until_cst", None)
                    acc.pop("last_risk_reason", None)

        self.mutate_state(_apply)

    def should_auto_refresh(self, user_id: str, interval_hours: float) -> bool:
        if interval_hours <= 0:
            return True
        key = user_id or "default"
        account = self.read_state().get("accounts", {}).get(key, {})
        last_str = str(account.get("last_refresh_cst") or "").strip()
        if not last_str:
            return True
        try:
            last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
        except ValueError:
            return True
        return (now_cst() - last_dt) >= timedelta(hours=float(interval_hours))
