"""UTC+8 local history persistence (JSONL), account state tracking, and weekly stats."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .logger import CST


def now_cst() -> datetime:
    """Return current time in Beijing time (UTC+8) without requiring tzdata."""
    return datetime.now(tz=CST)


def get_week_id(dt: datetime | None = None) -> str:
    """Return ISO week identifier in CST, e.g. `2026-W52`."""
    current = (dt or now_cst()).astimezone(CST)
    iso_year, iso_week, _ = current.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def week_date_range(week_id: str) -> tuple[str, str]:
    """Return (monday_date, sunday_date) strings for an ISO week id like `2026-W52`."""
    year_str, week_str = week_id.split("-W", 1)
    monday = datetime.fromisocalendar(int(year_str), int(week_str), 1).date()
    sunday = monday + timedelta(days=6)
    return monday.isoformat(), sunday.isoformat()


@dataclass
class EvaluationRecord:
    timestamp_cst: str
    date_cst: str
    week_id: str
    user_id: str
    nickname: str
    task_id: str
    work_id: str
    song_name: str
    task_kind: str  # "base" | "extra"
    score: int
    success: bool
    receipt_code: int
    receipt_message: str
    dry_run: bool = False
    wait_sec: float | None = None
    is_long_pause: bool = False


def format_interval_label(record: EvaluationRecord, prev_record: EvaluationRecord | None = None) -> str:
    """Format a song's waiting interval for display, falling back to timestamp delta for legacy rows."""
    if record.wait_sec is not None:
        if record.is_long_pause:
            return f"{record.wait_sec:.1f}s (长停顿)"
        return f"{record.wait_sec:.1f}s"

    if prev_record is not None and prev_record.date_cst == record.date_cst:
        try:
            t_cur = datetime.strptime(record.timestamp_cst, "%Y-%m-%d %H:%M:%S")
            t_prev = datetime.strptime(prev_record.timestamp_cst, "%Y-%m-%d %H:%M:%S")
            diff = (t_cur - t_prev).total_seconds()
            if 0 <= diff <= 600:
                return f"~{diff:.0f}s"
        except ValueError:
            pass
    return "-"


@dataclass
class WeeklyReport:
    week_id: str
    start_date: str
    end_date: str
    active_days: int = 0
    base_count: int = 0
    extra_count: int = 0
    total_count: int = 0
    success_count: int = 0
    failed_count: int = 0
    dry_run_count: int = 0
    risk_events: int = 0
    avg_wait_sec: float | None = None
    score_histogram: dict[int, int] = field(default_factory=dict)
    api_weekly_scores: dict[str, float] = field(default_factory=dict)

    @property
    def success_rate(self) -> float:
        effective = self.success_count + self.failed_count
        if effective == 0:
            return 0.0
        return (self.success_count / effective) * 100.0


class ProgressStore:
    """Stores per-evaluation receipts in JSONL and summary state in JSON."""

    def __init__(self, data_dir: str | Path = "data") -> None:
        self.data_dir = Path(data_dir)
        self.history_path = self.data_dir / "history.jsonl"
        self.state_path = self.data_dir / "state.json"

    def _ensure_dir(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def load_state(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return {"accounts": {}}
        try:
            with self.state_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("accounts"), dict):
                return data
        except Exception:
            pass
        return {"accounts": {}}

    def save_state(self, state: dict[str, Any]) -> None:
        self._ensure_dir()
        with self.state_path.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)

    def update_account_state(
        self,
        user_id: str,
        nickname: str,
        *,
        last_run_cst: str | None = None,
        last_refresh_cst: str | None = None,
        last_weekly_score: float | None = None,
        increment_date: str | None = None,
        increment_kind: str | None = None,
    ) -> None:
        key = user_id or "default"
        state = self.load_state()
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
        if increment_date and increment_kind in {"base", "extra"}:
            daily = account.setdefault("daily_counts", {})
            bucket = daily.setdefault(increment_date, {"base": 0, "extra": 0})
            bucket[increment_kind] = int(bucket.get(increment_kind, 0)) + 1
        self.save_state(state)

    def get_today_counts(self, user_id: str, today_cst: str) -> tuple[int, int]:
        key = user_id or "default"
        state = self.load_state()
        account = state["accounts"].get(key, {})
        bucket = (account.get("daily_counts") or {}).get(today_cst, {})
        return int(bucket.get("base", 0)), int(bucket.get("extra", 0))

    def set_risk_cooldown(self, user_id: str, nickname: str, hours: float, reason: str) -> str:
        """Persist a local risk-control cooldown deadline (UTC+8) and return it."""
        if hours <= 0:
            return ""
        until_cst = (now_cst() + timedelta(hours=float(hours))).strftime("%Y-%m-%d %H:%M:%S")
        key = user_id or "default"
        state = self.load_state()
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
        self.save_state(state)
        return until_cst

    def get_any_active_risk_cooldown(self) -> tuple[str, str, str] | None:
        """Return `(user_id, until_cst, reason)` if any account is currently cooling down."""
        state = self.load_state()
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
        """Clear saved risk-control cooldown state for one or all accounts."""
        state = self.load_state()
        accounts = state.get("accounts", {})
        changed = False
        targets = [user_id] if user_id is not None else list(accounts.keys())
        for key in targets:
            acc = accounts.get(key)
            if isinstance(acc, dict):
                if acc.pop("risk_cooldown_until_cst", None) is not None:
                    changed = True
                if acc.pop("last_risk_reason", None) is not None:
                    changed = True
        if changed:
            self.save_state(state)

    def should_auto_refresh(self, user_id: str, interval_hours: float) -> bool:
        """Return True if token refresh hasn't run within `interval_hours`."""
        if interval_hours <= 0:
            return True
        key = user_id or "default"
        state = self.load_state()
        account = state.get("accounts", {}).get(key, {})
        last_str = str(account.get("last_refresh_cst") or "").strip()
        if not last_str:
            return True
        try:
            last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
        except ValueError:
            return True
        return (now_cst() - last_dt) >= timedelta(hours=float(interval_hours))

    def append_record(self, record: EvaluationRecord) -> None:
        self._ensure_dir()
        with self.history_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
        if record.success and not record.dry_run:
            self.update_account_state(
                record.user_id,
                record.nickname,
                increment_date=record.date_cst,
                increment_kind=record.task_kind,
            )

    def load_records(self) -> list[EvaluationRecord]:
        if not self.history_path.is_file():
            return []
        records: list[EvaluationRecord] = []
        with self.history_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw_line = line.strip()
                if not raw_line:
                    continue
                try:
                    item = json.loads(raw_line)
                    records.append(EvaluationRecord(**item))
                except Exception:
                    continue
        return records

    def build_weekly_report(self, week_id: str | None = None) -> WeeklyReport:
        target_week = week_id or get_week_id()
        start_date, end_date = week_date_range(target_week)
        records = [r for r in self.load_records() if r.week_id == target_week]

        report = WeeklyReport(
            week_id=target_week,
            start_date=start_date,
            end_date=end_date,
        )
        active_dates: set[str] = set()
        score_counter: Counter[int] = Counter()
        wait_samples: list[float] = []

        for rec in records:
            if rec.dry_run:
                report.dry_run_count += 1
                continue
            active_dates.add(rec.date_cst)
            report.total_count += 1
            if rec.wait_sec is not None and rec.wait_sec > 0:
                wait_samples.append(float(rec.wait_sec))
            if rec.task_kind == "extra":
                report.extra_count += 1
            else:
                report.base_count += 1

            if rec.success:
                report.success_count += 1
                score_counter[int(rec.score)] += 1
            else:
                report.failed_count += 1
                if rec.receipt_code in {8821, 460, 405}:
                    report.risk_events += 1

        report.active_days = len(active_dates)
        report.score_histogram = dict(sorted(score_counter.items()))
        if wait_samples:
            report.avg_wait_sec = sum(wait_samples) / len(wait_samples)

        state = self.load_state()
        for acc in state.get("accounts", {}).values():
            nick = str(acc.get("nickname") or "未知账号")
            score = acc.get("last_weekly_score")
            if isinstance(score, (int, float)):
                report.api_weekly_scores[nick] = float(score)

        return report


def format_weekly_report(report: WeeklyReport, markdown: bool = False) -> str:
    """Format a WeeklyReport into clean Chinese plain text or Markdown."""
    hist_text = (
        ", ".join(f"{score}分×{count}" for score, count in report.score_histogram.items())
        if report.score_histogram
        else "暂无数据"
    )
    api_scores_text = (
        ", ".join(f"{nick}: {score:g}" for nick, score in report.api_weekly_scores.items())
        if report.api_weekly_scores
        else "暂无"
    )
    avg_wait_text = f"{report.avg_wait_sec:.1f}s" if report.avg_wait_sec is not None else "暂无"

    if markdown:
        lines = [
            f"### 音乐合伙人周报（{report.week_id}）",
            "",
            f"- 统计周期：`{report.start_date}` ~ `{report.end_date}`（北京时间 UTC+8）",
            f"- 活跃天数：{report.active_days} 天",
            f"- 提交统计：合计 **{report.total_count}** 次（基础 {report.base_count} / 额外 {report.extra_count}）",
            f"- 成功率：**{report.success_rate:.1f}%**（成功 {report.success_count} / 失败 {report.failed_count}）",
            f"- 平均听歌间隔：{avg_wait_text}",
            f"- 评分分布：{hist_text}",
            f"- 接口本周积分：{api_scores_text}",
            f"- 演练记录：{report.dry_run_count} 次",
            f"- 风控拦截：{report.risk_events} 次",
        ]
        return "\n".join(lines)

    lines = [
        f"=== 音乐合伙人周报 ({report.week_id}) ===",
        f"统计周期    : {report.start_date} ~ {report.end_date} (UTC+8)",
        f"活跃天数    : {report.active_days} 天",
        f"提交统计    : 合计 {report.total_count} 次 (基础 {report.base_count} / 额外 {report.extra_count})",
        f"成功率      : {report.success_rate:.1f}% (成功 {report.success_count} / 失败 {report.failed_count})",
        f"平均听歌间隔: {avg_wait_text}",
        f"评分分布    : {hist_text}",
        f"接口本周积分: {api_scores_text}",
        f"演练记录    : {report.dry_run_count} 次",
        f"风控拦截    : {report.risk_events} 次",
    ]
    return "\n".join(lines)
