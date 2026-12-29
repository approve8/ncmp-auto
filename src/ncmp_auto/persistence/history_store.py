"""JSONL history store with byte-fingerprinted incremental cache, lazy indexes, and streaming CSV."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Iterable, Iterator

from ..locks import FileLockTimeoutError, file_lock
from .models import (
    EvaluationRecord,
    StateLockError,
    file_sig,
    format_interval_label,
)

_FINGERPRINT_BYTES = 256
_STR_POOL_LIMIT = 4096
_WAIT_CACHE_LIMIT = 4096
_CSV_BATCH_SIZE = 2048
_CSV_HEADER = (
    "时间(UTC+8)",
    "日期",
    "周次",
    "账号ID",
    "昵称",
    "任务类型",
    "歌曲名称",
    "作品ID",
    "综合评分",
    "三维度明细",
    "等待间隔",
    "长停顿",
    "结果",
    "回执码",
    "回执信息",
    "模式",
)


def _safe_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    try:
        return int(str(val))
    except (TypeError, ValueError):
        return default


def _safe_float_opt(val: object) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val))
    except (TypeError, ValueError):
        return None


def _parse_record_line(
    raw_bytes: bytes,
    str_pool: dict[str, str] | None = None,
) -> EvaluationRecord | None:
    if not raw_bytes:
        return None
    if raw_bytes[0] == 123:  # b"{"
        payload = raw_bytes
    else:
        payload = raw_bytes.strip()
        if not payload:
            return None
    try:
        item = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if type(item) is not dict:
        return None
    return _record_from_dict(item, str_pool)


def _record_from_dict(
    item: dict[str, object],
    str_pool: dict[str, str] | None = None,
) -> EvaluationRecord | None:
    _type = type
    g = item.get
    pool_ok = str_pool is not None and len(str_pool) < _STR_POOL_LIMIT
    ps = str_pool.setdefault if str_pool is not None else None
    try:
        v = g("date_cst")
        if _type(v) is str:
            dt_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            dt_s = str(v or "")

        v = g("week_id")
        if _type(v) is str:
            wk_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            wk_s = str(v or "")

        v = g("user_id")
        if _type(v) is str:
            uid_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            uid_s = str(v or "")

        v = g("nickname")
        if _type(v) is str:
            nk_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            nk_s = str(v or "")

        v = g("task_id")
        if _type(v) is str:
            tk_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            tk_s = str(v or "")

        v = g("task_kind")
        if _type(v) is str and v:
            kd_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            kd_s = str(v or "base")

        v = g("receipt_message")
        if _type(v) is str:
            rm_s = ps(v, v) if (pool_ok and ps is not None) else v
        else:
            rm_s = str(v or "")

        v = g("timestamp_cst")
        ts_s = v if _type(v) is str else str(v or "")

        v = g("work_id")
        wi_s = v if _type(v) is str else str(v or "")

        v = g("song_name")
        sn_s = v if _type(v) is str else str(v or "")

        sc_raw = g("score")
        sc = sc_raw if _type(sc_raw) is int else _safe_int(sc_raw, 0)

        rc_raw = g("receipt_code")
        rc = rc_raw if _type(rc_raw) is int else _safe_int(rc_raw, 0)

        ws_raw = g("wait_sec")
        ws = ws_raw if (ws_raw is None or _type(ws_raw) is float) else _safe_float_opt(ws_raw)

        raw_dims = g("dimension_scores")
        if _type(raw_dims) is dict and raw_dims:
            if pool_ok and ps is not None:
                dims: dict[str, int] | None = {
                    (ps(k, k) if _type(k) is str else str(k)): (
                        dv if _type(dv) is int else _safe_int(dv)
                    )
                    for k, dv in raw_dims.items()
                }
            else:
                dims = {
                    (k if _type(k) is str else str(k)): (
                        dv if _type(dv) is int else _safe_int(dv)
                    )
                    for k, dv in raw_dims.items()
                }
        else:
            dims = None

        return EvaluationRecord(
            timestamp_cst=ts_s,
            date_cst=dt_s,
            week_id=wk_s,
            user_id=uid_s,
            nickname=nk_s,
            task_id=tk_s,
            work_id=wi_s,
            song_name=sn_s,
            task_kind=kd_s,
            score=sc,
            success=bool(g("success", False)),
            receipt_code=rc,
            receipt_message=rm_s,
            dry_run=bool(g("dry_run", False)),
            wait_sec=ws,
            is_long_pause=bool(g("is_long_pause", False)),
            dimension_scores=dims,
        )
    except Exception:
        return None


def _read_fingerprints(fh, offset: int) -> tuple[bytes, bytes]:
    if offset <= 0:
        return b"", b""
    head_len = min(_FINGERPRINT_BYTES, offset)
    fh.seek(0)
    head_fp = fh.read(head_len)
    tail_start = max(0, offset - _FINGERPRINT_BYTES)
    fh.seek(tail_start)
    tail_fp = fh.read(offset - tail_start)
    return head_fp, tail_fp


class HistoryStore:
    """High-performance JSONL history manager with fingerprinted incremental reload & lazy indexes."""

    def __init__(self, data_dir: Path, *, on_record_mutation: object | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.history_path = self.data_dir / "history.jsonl"
        self.history_lock_path = self.data_dir / "history.jsonl.lock"
        self._records_sig: tuple[int, int, int] | None = None
        self._records_offset: int = 0
        self._head_fp: bytes = b""
        self._tail_fp: bytes = b""
        self._committed: list[EvaluationRecord] = []
        self._tail: list[EvaluationRecord] = []
        # Low-cardinality string pool scoped to this HistoryStore instance
        self._str_pool: dict[str, str] = {}
        # On-demand interval formatting caches (sparse legacy delta map + bounded wait_sec labels)
        self._wait_label_cache: dict[tuple[float, bool], str] = {}
        self._legacy_intervals: dict[int, str] = {}
        self._tail_intervals: list[str] = []
        self._prev_by_uid: dict[str, EvaluationRecord] = {}
        # Lightweight query metadata kept up-to-date on committed append/load
        self._unique_nicknames: set[str] = set()
        self._work_ids_all_lower_or_digit: bool = True
        # Lazy per-dimension secondary indexes (None until first requested)
        self._by_week: dict[str, list[int]] | None = None
        self._by_date: dict[str, list[int]] | None = None
        self._by_user: dict[str, list[int]] | None = None
        self._completed_dates_all: set[str] | None = None
        self._completed_dates_by_user: dict[str, set[str]] | None = None
        self.malformed_line_count: int = 0
        self.mutation_seq: int = 0

    def _reset_state(self) -> None:
        self._records_sig = None
        self._records_offset = 0
        self._head_fp = b""
        self._tail_fp = b""
        self._committed = []
        self._tail = []
        self._str_pool = {}
        self._wait_label_cache = {}
        self._legacy_intervals = {}
        self._tail_intervals = []
        self._prev_by_uid = {}
        self._unique_nicknames = set()
        self._work_ids_all_lower_or_digit = True
        self._by_week = None
        self._by_date = None
        self._by_user = None
        self._completed_dates_all = None
        self._completed_dates_by_user = None
        self.malformed_line_count = 0

    def _append_committed(self, rec: EvaluationRecord) -> None:
        idx = len(self._committed)
        uid_key = rec.user_id or "default"
        if rec.wait_sec is None:
            prev = self._prev_by_uid.get(uid_key)
            if prev is not None and prev.date_cst == rec.date_cst:
                self._legacy_intervals[idx] = format_interval_label(rec, prev)
        self._prev_by_uid[uid_key] = rec
        self._committed.append(rec)
        self._unique_nicknames.add(rec.nickname)
        if self._work_ids_all_lower_or_digit:
            wi = rec.work_id
            if wi and not (wi.isascii() and (wi.islower() or wi.isdigit())):
                self._work_ids_all_lower_or_digit = False
        # Incrementally update only indexes that have already been materialized
        if self._by_week is not None and rec.week_id:
            self._by_week.setdefault(rec.week_id, []).append(idx)
        if self._by_date is not None and rec.date_cst:
            self._by_date.setdefault(rec.date_cst, []).append(idx)
        if self._by_user is not None:
            self._by_user.setdefault(rec.user_id, []).append(idx)
        if (
            self._completed_dates_all is not None
            and self._completed_dates_by_user is not None
            and rec.success
            and not rec.dry_run
            and rec.date_cst
        ):
            self._completed_dates_all.add(rec.date_cst)
            self._completed_dates_by_user.setdefault(rec.user_id, set()).add(rec.date_cst)

    def _ensure_week_index(self) -> dict[str, list[int]]:
        idx_map = self._by_week
        if idx_map is None:
            idx_map = {}
            setdefault = idx_map.setdefault
            for i, rec in enumerate(self._committed):
                wk = rec.week_id
                if wk:
                    setdefault(wk, []).append(i)
            self._by_week = idx_map
        return idx_map

    def _ensure_date_index(self) -> dict[str, list[int]]:
        idx_map = self._by_date
        if idx_map is None:
            idx_map = {}
            setdefault = idx_map.setdefault
            for i, rec in enumerate(self._committed):
                dt = rec.date_cst
                if dt:
                    setdefault(dt, []).append(i)
            self._by_date = idx_map
        return idx_map

    def _ensure_user_index(self) -> dict[str, list[int]]:
        idx_map = self._by_user
        if idx_map is None:
            idx_map = {}
            setdefault = idx_map.setdefault
            for i, rec in enumerate(self._committed):
                setdefault(rec.user_id, []).append(i)
            self._by_user = idx_map
        return idx_map

    def _ensure_completed_index(self) -> tuple[set[str], dict[str, set[str]]]:
        done_all = self._completed_dates_all
        done_by_user = self._completed_dates_by_user
        if done_all is None or done_by_user is None:
            done_all = set()
            done_by_user = {}
            all_add = done_all.add
            setdefault = done_by_user.setdefault
            for rec in self._committed:
                if rec.success and not rec.dry_run and rec.date_cst:
                    all_add(rec.date_cst)
                    setdefault(rec.user_id, set()).add(rec.date_cst)
            self._completed_dates_all = done_all
            self._completed_dates_by_user = done_by_user
        return done_all, done_by_user

    def _interval_for_committed(self, idx: int, rec: EvaluationRecord) -> str:
        ws = rec.wait_sec
        if ws is not None:
            lp = rec.is_long_pause
            key = (ws, lp)
            cache = self._wait_label_cache
            iv = cache.get(key)
            if iv is None:
                iv = f"{ws:.1f}s (长停顿)" if lp else f"{ws:.1f}s"
                if len(cache) < _WAIT_CACHE_LIMIT:
                    cache[key] = iv
            return iv
        return self._legacy_intervals.get(idx, "-")

    def _build_tail_intervals(self, tail_recs: list[EvaluationRecord]) -> list[str]:
        if not tail_recs:
            return []
        local_prev: dict[str, EvaluationRecord] = {}
        result: list[str] = []
        for rec in tail_recs:
            uid_key = rec.user_id or "default"
            prev = local_prev.get(uid_key)
            if prev is None:
                prev = self._prev_by_uid.get(uid_key)
            result.append(format_interval_label(rec, prev))
            local_prev[uid_key] = rec
        return result

    def _ensure_loaded(self) -> None:
        sig = file_sig(self.history_path)
        if sig is None:
            if self._records_sig is not None or self._committed or self._tail:
                self._reset_state()
            return
        if sig == self._records_sig:
            return

        # Attempt incremental read ONLY when inode matches, size >= offset, and byte fingerprints agree.
        can_incremental = (
            self._records_sig is not None
            and sig[2] == self._records_sig[2]
            and sig[1] >= self._records_offset
            and self._records_offset > 0
        )
        if can_incremental:
            with self.history_path.open("rb") as fh:
                cur_head, cur_tail = _read_fingerprints(fh, self._records_offset)
                if cur_head == self._head_fp and cur_tail == self._tail_fp:
                    fh.seek(self._records_offset)
                    new_offset = self._records_offset
                    new_tail: list[EvaluationRecord] = []
                    pool = self._str_pool
                    for raw_line in fh:
                        rec = _parse_record_line(raw_line, pool)
                        if raw_line.endswith(b"\n"):
                            if rec is not None:
                                self._append_committed(rec)
                            elif raw_line.strip():
                                self.malformed_line_count += 1
                            new_offset += len(raw_line)
                        else:
                            if rec is not None:
                                new_tail.append(rec)
                            elif raw_line.strip():
                                self.malformed_line_count += 1
                    self._tail = new_tail
                    self._tail_intervals = self._build_tail_intervals(new_tail)
                    self._records_offset = new_offset
                    self._head_fp, self._tail_fp = _read_fingerprints(fh, new_offset)
                    self._records_sig = sig
                    return

        # Full clean reload (first load, file replaced, truncated, or content rewritten)
        self._reset_state()
        offset = 0
        malformed = 0
        tail_recs: list[EvaluationRecord] = []
        committed = self._committed
        append_rec = committed.append
        pool = self._str_pool
        ps = pool.setdefault
        legacy_iv = self._legacy_intervals
        prev_by_uid = self._prev_by_uid
        nicks_add = self._unique_nicknames.add
        all_wi_lower = True
        loads = json.loads
        ER = EvaluationRecord
        _type = type
        fmt_iv = format_interval_label
        pool_limit = _STR_POOL_LIMIT
        safe_int = _safe_int
        safe_float_opt = _safe_float_opt

        with self.history_path.open("rb") as fh:
            for raw_line in fh:
                is_nl = raw_line.endswith(b"\n")
                if raw_line and raw_line[0] == 123:  # b"{"
                    payload = raw_line
                else:
                    payload = raw_line.strip()
                    if not payload:
                        if is_nl:
                            offset += len(raw_line)
                        continue
                try:
                    item = loads(payload)
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    malformed += 1
                    if is_nl:
                        offset += len(raw_line)
                    continue
                if _type(item) is not dict:
                    malformed += 1
                    if is_nl:
                        offset += len(raw_line)
                    continue

                try:
                    g = item.get
                    pool_ok = len(pool) < pool_limit

                    v = g("date_cst")
                    dt_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("week_id")
                    wk_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("user_id")
                    uid_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("nickname")
                    nk_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("task_id")
                    tk_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("task_kind")
                    kd_s = (ps(v, v) if pool_ok else v) if (_type(v) is str and v) else str(v or "base")
                    v = g("receipt_message")
                    rm_s = (ps(v, v) if pool_ok else v) if _type(v) is str else str(v or "")
                    v = g("timestamp_cst")
                    ts_s = v if _type(v) is str else str(v or "")
                    v = g("work_id")
                    wi_s = v if _type(v) is str else str(v or "")
                    v = g("song_name")
                    sn_s = v if _type(v) is str else str(v or "")

                    sc_raw = g("score")
                    sc = sc_raw if _type(sc_raw) is int else safe_int(sc_raw, 0)
                    rc_raw = g("receipt_code")
                    rc = rc_raw if _type(rc_raw) is int else safe_int(rc_raw, 0)
                    ws_raw = g("wait_sec")
                    ws = ws_raw if (ws_raw is None or _type(ws_raw) is float) else safe_float_opt(ws_raw)

                    raw_dims = g("dimension_scores")
                    if _type(raw_dims) is dict and raw_dims:
                        if pool_ok:
                            dims: dict[str, int] | None = {
                                (ps(k, k) if _type(k) is str else str(k)): (
                                    dv if _type(dv) is int else safe_int(dv)
                                )
                                for k, dv in raw_dims.items()
                            }
                        else:
                            dims = {
                                (k if _type(k) is str else str(k)): (
                                    dv if _type(dv) is int else safe_int(dv)
                                )
                                for k, dv in raw_dims.items()
                            }
                    else:
                        dims = None

                    rec = ER(
                        ts_s,
                        dt_s,
                        wk_s,
                        uid_s,
                        nk_s,
                        tk_s,
                        wi_s,
                        sn_s,
                        kd_s,
                        sc,
                        bool(g("success", False)),
                        rc,
                        rm_s,
                        bool(g("dry_run", False)),
                        ws,
                        bool(g("is_long_pause", False)),
                        dims,
                    )
                except Exception:
                    malformed += 1
                    if is_nl:
                        offset += len(raw_line)
                    continue

                if is_nl:
                    uid_key = uid_s or "default"
                    if ws is None:
                        prev = prev_by_uid.get(uid_key)
                        if prev is not None and prev.date_cst == dt_s:
                            legacy_iv[len(committed)] = fmt_iv(rec, prev)
                    prev_by_uid[uid_key] = rec
                    append_rec(rec)
                    nicks_add(nk_s)
                    if all_wi_lower and wi_s and not (wi_s.isascii() and (wi_s.islower() or wi_s.isdigit())):
                        all_wi_lower = False
                    offset += len(raw_line)
                else:
                    tail_recs.append(rec)

            self._records_offset = offset
            self._head_fp, self._tail_fp = _read_fingerprints(fh, offset)
        self._work_ids_all_lower_or_digit = all_wi_lower
        self.malformed_line_count = malformed
        self._tail = tail_recs
        self._tail_intervals = self._build_tail_intervals(tail_recs)
        self._records_sig = sig

    def append_record(self, record: EvaluationRecord, *, backup_available_fn=None) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        line_bytes = (json.dumps(asdict(record), ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with file_lock(self.history_lock_path):
                prev_sig = file_sig(self.history_path)
                cache_aligned = prev_sig == self._records_sig
                needs_sep = False
                if self.history_path.is_file() and self.history_path.stat().st_size > 0:
                    with self.history_path.open("rb") as chk:
                        chk.seek(-1, 2)
                        if chk.read(1) != b"\n":
                            needs_sep = True
                with self.history_path.open("ab") as fh:
                    if needs_sep:
                        fh.write(b"\n")
                    fh.write(line_bytes)
                new_sig = file_sig(self.history_path)
                if (
                    cache_aligned
                    and not needs_sep
                    and not self._tail
                    and new_sig is not None
                    and (prev_sig is None or self._records_offset == prev_sig[1])
                ):
                    self._append_committed(record)
                    self._records_offset = new_sig[1]
                    # Refresh byte fingerprints in memory cheaply without re-reading the whole file
                    if len(self._head_fp) < _FINGERPRINT_BYTES:
                        self._head_fp = (self._head_fp + line_bytes)[:_FINGERPRINT_BYTES]
                    self._tail_fp = (self._tail_fp + line_bytes)[-_FINGERPRINT_BYTES:]
                    self._records_sig = new_sig
                else:
                    self._records_sig = None
                self.mutation_seq += 1
        except FileLockTimeoutError as exc:
            bak_ok = bool(backup_available_fn()) if callable(backup_available_fn) else False
            raise StateLockError(str(exc), backup_available=bak_ok) from exc

    def load_records(self) -> list[EvaluationRecord]:
        self._ensure_loaded()
        if not self._tail:
            return list(self._committed)
        return [*self._committed, *self._tail]

    def get_total_count(self) -> int:
        self._ensure_loaded()
        return len(self._committed) + len(self._tail)

    def get_available_weeks(self) -> list[str]:
        self._ensure_loaded()
        weeks = set(self._ensure_week_index().keys())
        for rec in self._tail:
            if rec.week_id:
                weeks.add(rec.week_id)
        return sorted(weeks, reverse=True)

    def get_records_for_week(self, week_id: str, *, user_id: str | None = None) -> list[EvaluationRecord]:
        self._ensure_loaded()
        filter_uid = (user_id or "").strip()
        indices = self._ensure_week_index().get(week_id, ())
        committed = self._committed
        out = [
            committed[i]
            for i in indices
            if (not filter_uid or committed[i].user_id == filter_uid)
        ]
        for rec in self._tail:
            if rec.week_id == week_id and (not filter_uid or rec.user_id == filter_uid):
                out.append(rec)
        return out

    def get_records_for_dates(
        self,
        dates: Iterable[str],
        *,
        user_id: str | None = None,
        strict_empty: bool = False,
    ) -> list[EvaluationRecord]:
        """Return records strictly matching `dates` using lazy `_by_date` index."""
        filter_uid = (user_id or "").strip()
        if strict_empty and not filter_uid:
            return []
        self._ensure_loaded()
        date_set = set(dates)
        if not date_set:
            return []
        by_date = self._ensure_date_index()
        matched_idx: list[int] = []
        for d in date_set:
            idxs = by_date.get(d)
            if idxs:
                matched_idx.extend(idxs)
        matched_idx.sort()
        committed = self._committed
        out = [
            committed[i]
            for i in matched_idx
            if (not filter_uid or committed[i].user_id == filter_uid)
        ]
        for rec in self._tail:
            if rec.date_cst in date_set and (not filter_uid or rec.user_id == filter_uid):
                out.append(rec)
        return out

    def get_completed_dates_from_history(
        self,
        user_id: str | None = None,
        *,
        strict_empty: bool = False,
    ) -> set[str]:
        filter_uid = (user_id or "").strip()
        if strict_empty and not filter_uid:
            return set()
        self._ensure_loaded()
        done_all, done_by_user = self._ensure_completed_index()
        res = set(done_by_user.get(filter_uid, ())) if filter_uid else set(done_all)
        for rec in self._tail:
            if rec.success and not rec.dry_run and rec.date_cst:
                if not filter_uid or rec.user_id == filter_uid:
                    res.add(rec.date_cst)
        return res

    def _iter_filtered_records(
        self,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        strict_empty: bool = False,
        reverse_order: bool = False,
    ) -> Iterator[tuple[EvaluationRecord, str]]:
        filter_uid = (user_id or "").strip()
        if strict_empty and not filter_uid:
            return
        self._ensure_loaded()
        needle = (query or "").strip().lower()
        start_s = (start_date or "").strip()
        end_s = (end_date or "").strip()
        committed = self._committed

        # Choose at most one lazy index to avoid unnecessary index materialization
        candidate_indices: list[int] | None = None
        if week_id:
            candidate_indices = self._ensure_week_index().get(week_id, [])
        elif filter_uid:
            candidate_indices = self._ensure_user_index().get(filter_uid, [])

        matched_nicks = (
            {n for n in self._unique_nicknames if needle in n.lower()}
            if needle
            else None
        )
        check_nicks = bool(matched_nicks)
        wi_lower_fast = self._work_ids_all_lower_or_digit
        iv_for = self._interval_for_committed
        filter_dry_exclude = not only_dry_run and not include_dry_run

        if reverse_order and self._tail:
            for rec, iv in zip(reversed(self._tail), reversed(self._tail_intervals)):
                if week_id and rec.week_id != week_id:
                    continue
                if filter_uid and rec.user_id != filter_uid:
                    continue
                if only_dry_run:
                    if not rec.dry_run:
                        continue
                elif filter_dry_exclude and rec.dry_run:
                    continue
                if start_s and rec.date_cst < start_s:
                    continue
                if end_s and rec.date_cst > end_s:
                    continue
                if needle:
                    if not (
                        (check_nicks and rec.nickname in matched_nicks)
                        or needle in rec.song_name.lower()
                        or needle in rec.work_id.lower()
                    ):
                        continue
                yield rec, iv

        if candidate_indices is not None:
            idx_iter: Iterable[int] = reversed(candidate_indices) if reverse_order else candidate_indices
            for i in idx_iter:
                rec = committed[i]
                if week_id and rec.week_id != week_id:
                    continue
                if filter_uid and rec.user_id != filter_uid:
                    continue
                if only_dry_run:
                    if not rec.dry_run:
                        continue
                elif filter_dry_exclude and rec.dry_run:
                    continue
                if start_s and rec.date_cst < start_s:
                    continue
                if end_s and rec.date_cst > end_s:
                    continue
                if needle:
                    if not (
                        (check_nicks and rec.nickname in matched_nicks)
                        or needle in rec.song_name.lower()
                        or (needle in rec.work_id if wi_lower_fast else needle in rec.work_id.lower())
                    ):
                        continue
                yield rec, iv_for(i, rec)
        elif not reverse_order:
            for i, rec in enumerate(committed):
                if only_dry_run:
                    if not rec.dry_run:
                        continue
                elif filter_dry_exclude and rec.dry_run:
                    continue
                if start_s and rec.date_cst < start_s:
                    continue
                if end_s and rec.date_cst > end_s:
                    continue
                if needle:
                    if not (
                        (check_nicks and rec.nickname in matched_nicks)
                        or needle in rec.song_name.lower()
                        or (needle in rec.work_id if wi_lower_fast else needle in rec.work_id.lower())
                    ):
                        continue
                yield rec, iv_for(i, rec)
        else:
            for i in range(len(committed) - 1, -1, -1):
                rec = committed[i]
                if only_dry_run:
                    if not rec.dry_run:
                        continue
                elif filter_dry_exclude and rec.dry_run:
                    continue
                if start_s and rec.date_cst < start_s:
                    continue
                if end_s and rec.date_cst > end_s:
                    continue
                if needle:
                    if not (
                        (check_nicks and rec.nickname in matched_nicks)
                        or needle in rec.song_name.lower()
                        or (needle in rec.work_id if wi_lower_fast else needle in rec.work_id.lower())
                    ):
                        continue
                yield rec, iv_for(i, rec)

        if not reverse_order and self._tail:
            for rec, iv in zip(self._tail, self._tail_intervals):
                if week_id and rec.week_id != week_id:
                    continue
                if filter_uid and rec.user_id != filter_uid:
                    continue
                if only_dry_run:
                    if not rec.dry_run:
                        continue
                elif filter_dry_exclude and rec.dry_run:
                    continue
                if start_s and rec.date_cst < start_s:
                    continue
                if end_s and rec.date_cst > end_s:
                    continue
                if needle:
                    if not (
                        (check_nicks and rec.nickname in matched_nicks)
                        or needle in rec.song_name.lower()
                        or needle in rec.work_id.lower()
                    ):
                        continue
                yield rec, iv

    def query_records(
        self,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        strict_empty: bool = False,
    ) -> list[tuple[EvaluationRecord, str]]:
        """Return filtered `(record, interval_label)` pairs using lazy indexes & low-alloc search."""
        return list(
            self._iter_filtered_records(
                week_id=week_id,
                user_id=user_id,
                query=query,
                include_dry_run=include_dry_run,
                only_dry_run=only_dry_run,
                start_date=start_date,
                end_date=end_date,
                strict_empty=strict_empty,
                reverse_order=False,
            )
        )

    def export_records_csv(
        self,
        dest_path: str | Path,
        *,
        week_id: str | None = None,
        user_id: str | None = None,
        query: str = "",
        include_dry_run: bool = True,
        only_dry_run: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
        strict_empty: bool = False,
        reverse_order: bool = False,
    ) -> int:
        """Stream filtered records directly to an Excel-friendly UTF-8 BOM CSV file."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        count = 0
        batch: list[tuple[object, ...]] = []
        bapp = batch.append
        batch_size = _CSV_BATCH_SIZE

        with target.open("w", encoding="utf-8-sig", newline="", buffering=65536) as fh:
            writer = csv.writer(fh)
            writer.writerow(_CSV_HEADER)
            for rec, iv in self._iter_filtered_records(
                week_id=week_id,
                user_id=user_id,
                query=query,
                include_dry_run=include_dry_run,
                only_dry_run=only_dry_run,
                start_date=start_date,
                end_date=end_date,
                strict_empty=strict_empty,
                reverse_order=reverse_order,
            ):
                dims = rec.dimension_scores
                dim_text = " / ".join([f"{k}:{v}" for k, v in dims.items()]) if dims else ""
                if rec.receipt_code == -2:
                    result_label = "结果待核对"
                else:
                    result_label = "成功" if rec.success else "失败"
                bapp(
                    (
                        rec.timestamp_cst,
                        rec.date_cst,
                        rec.week_id,
                        rec.user_id,
                        rec.nickname,
                        "额外" if rec.task_kind == "extra" else "基础",
                        rec.song_name,
                        rec.work_id,
                        rec.score,
                        dim_text,
                        iv,
                        "是" if rec.is_long_pause else "否",
                        result_label,
                        rec.receipt_code,
                        rec.receipt_message,
                        "演练" if rec.dry_run else "正式",
                    )
                )
                count += 1
                if len(batch) >= batch_size:
                    writer.writerows(batch)
                    batch.clear()
            if batch:
                writer.writerows(batch)
        return count
