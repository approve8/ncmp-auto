"""Indexed ISO-week report builder and Chinese plain-text / Markdown formatter."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .history_store import HistoryStore
from .models import (
    WeeklyReport,
    WeeklyScoreSnapshot,
    get_week_id,
    is_valid_number,
    week_date_range,
)
from .state_store import StateStore


class ReportStore:
    """Builds weekly reports via `HistoryStore`'s `_by_week` index and `StateStore` snapshots."""

    def __init__(self, state_store: StateStore, history_store: HistoryStore) -> None:
        self._state = state_store
        self._history = history_store

    def build_weekly_report(
        self,
        week_id: str | None = None,
        user_id: str | None = None,
        *,
        strict_empty: bool = False,
    ) -> WeeklyReport:
        target_week = week_id or get_week_id()
        filter_uid = (user_id or "").strip()
        start_date, end_date = week_date_range(target_week)
        report = WeeklyReport(
            week_id=target_week,
            start_date=start_date,
            end_date=end_date,
        )
        if strict_empty and not filter_uid:
            return report

        records = self._history.get_records_for_week(target_week, user_id=filter_uid or None)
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
                if rec.dimension_scores:
                    report.multi_dim_count += 1
            else:
                report.failed_count += 1
                if rec.receipt_code in {8821, 460, 405}:
                    report.risk_events += 1

        report.active_days = len(active_dates)
        report.score_histogram = dict(sorted(score_counter.items()))
        if wait_samples:
            report.avg_wait_sec = sum(wait_samples) / len(wait_samples)

        state = self._state.read_state()
        for uid, acc in state.get("accounts", {}).items():
            if not isinstance(acc, dict):
                continue
            if filter_uid and uid != filter_uid:
                continue
            nick = str(acc.get("nickname") or f"账号_{uid}")
            snaps = acc.get("weekly_score_snapshots")
            snap_entry: dict[str, Any] | None = None
            if isinstance(snaps, dict) and isinstance(snaps.get(target_week), dict):
                snap_entry = snaps[target_week]
            elif (
                not isinstance(snaps, dict)
                and acc.get("last_weekly_score_week_id") == target_week
                and is_valid_number(acc.get("last_weekly_score"))
            ):
                snap_entry = {
                    "week_id": target_week,
                    "weekly_score": acc.get("last_weekly_score"),
                    "period_score": acc.get("last_period_score"),
                    "period_index": acc.get("last_period_index"),
                    "week_in_period": acc.get("last_week_in_period"),
                }

            if snap_entry is None:
                continue
            w_val = snap_entry.get("weekly_score")
            p_val = snap_entry.get("period_score")
            w_score = float(w_val) if is_valid_number(w_val) else None
            p_score = float(p_val) if is_valid_number(p_val) else None
            if w_score is None and p_score is None:
                continue
            report.account_nicknames[uid] = nick
            report.account_snapshots[uid] = WeeklyScoreSnapshot(
                week_id=target_week,
                weekly_score=w_score,
                period_score=p_score,
                period_index=snap_entry.get("period_index") if type(snap_entry.get("period_index")) is int else None,
                week_in_period=snap_entry.get("week_in_period") if type(snap_entry.get("week_in_period")) is int else None,
                updated_at_cst=str(snap_entry.get("updated_at_cst") or ""),
            )
            if w_score is not None:
                report.api_weekly_scores[uid] = w_score
            if p_score is not None:
                report.api_period_scores[uid] = p_score

        return report


def _format_score_map(scores: dict[str, float], nicknames: dict[str, str]) -> str:
    if not scores:
        return "暂无数据"
    nick_counts = Counter(nicknames.get(uid, uid) for uid in scores)
    parts: list[str] = []
    for uid, score in scores.items():
        nick = nicknames.get(uid, uid)
        if nick_counts[nick] > 1 or len(scores) > 1:
            parts.append(f"{nick}({uid}): {score:g}")
        else:
            parts.append(f"{nick}: {score:g}")
    return ", ".join(parts)


def format_weekly_report(report: WeeklyReport, markdown: bool = False) -> str:
    """Format a WeeklyReport into clean Chinese plain text or Markdown."""
    hist_text = (
        ", ".join(f"{score}分×{count}" for score, count in report.score_histogram.items())
        if report.score_histogram
        else "暂无数据"
    )
    api_scores_text = _format_score_map(report.api_weekly_scores, report.account_nicknames)
    period_scores_text = (
        _format_score_map(report.api_period_scores, report.account_nicknames)
        if report.api_period_scores
        else ""
    )
    avg_wait_text = f"{report.avg_wait_sec:.1f}s" if report.avg_wait_sec is not None else "暂无数据"

    if markdown:
        lines = [
            f"### 音乐合伙人周报（{report.week_id}）",
            "",
            f"- 统计周期：`{report.start_date}` ~ `{report.end_date}`（北京时间 UTC+8）",
            f"- 活跃天数：{report.active_days} 天",
            f"- 提交统计：合计 **{report.total_count}** 次（基础 {report.base_count} / 额外 {report.extra_count}）",
            f"- 成功率：**{report.success_rate:.1f}%**（成功 {report.success_count} / 失败 {report.failed_count}）",
            f"- 平均听歌间隔：{avg_wait_text}",
            f"- 三维度评定：{report.multi_dim_count} 次",
            f"- 评分分布：{hist_text}",
            f"- 接口本周积分：{api_scores_text}",
        ]
        if period_scores_text:
            lines.append(f"- 官方本期累计：{period_scores_text}")
        lines.extend(
            [
                f"- 演练记录：{report.dry_run_count} 次",
                f"- 风控拦截：{report.risk_events} 次",
            ]
        )
        return "\n".join(lines)

    lines = [
        f"=== 音乐合伙人周报 ({report.week_id}) ===",
        f"统计周期    : {report.start_date} ~ {report.end_date} (UTC+8)",
        f"活跃天数    : {report.active_days} 天",
        f"提交统计    : 合计 {report.total_count} 次 (基础 {report.base_count} / 额外 {report.extra_count})",
        f"成功率      : {report.success_rate:.1f}% (成功 {report.success_count} / 失败 {report.failed_count})",
        f"平均听歌间隔: {avg_wait_text}",
        f"三维度评定  : {report.multi_dim_count} 次",
        f"评分分布    : {hist_text}",
        f"接口本周积分: {api_scores_text}",
    ]
    if period_scores_text:
        lines.append(f"官方本期累计: {period_scores_text}")
    lines.extend(
        [
            f"演练记录    : {report.dry_run_count} 次",
            f"风控拦截    : {report.risk_events} 次",
        ]
    )
    return "\n".join(lines)
