"""Page 4: 数据统计 (Stats) — KPI cards, daily trend bar chart, weekly score line chart, Markdown report."""

from __future__ import annotations

import tkinter as tk
from datetime import timedelta
from pathlib import Path
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from typing import TYPE_CHECKING

from ...storage import format_weekly_report, get_week_id, now_cst
from ..charts import DailyBarPoint, DailyTrendChart, ScoreLinePoint, ScoreTrendChart
from ..lifecycle import open_directory
from ..theme import MONO_FAMILY, ThemePalette
from ..widgets import CardFrame, MetricCard, StatusBadge

if TYPE_CHECKING:
    from ..app import NcmpGuiApp


class StatsPage(ttk.Frame):
    """Analytics page combining KPI cards, Canvas trend charts, and weekly Markdown report."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []

        # Top filter card
        top_card = CardFrame(self, p, padding=(12, 10))
        top_card.pack(fill="x", pady=(0, 12))
        self._cards.append(top_card)

        row = ttk.Frame(top_card.inner, style="Card.TFrame")
        row.pack(fill="x")

        ttk.Label(row, text="周次:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.week_var = tk.StringVar(value=get_week_id())
        app.week_combo = ttk.Combobox(row, textvariable=app.week_var, width=11, state="readonly")
        app.week_combo.pack(side="left", padx=(0, 10))
        app.week_combo.bind("<<ComboboxSelected>>", lambda _e: app._refresh_stats_view(force=True))

        ttk.Label(row, text="账号:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.stats_account_var = tk.StringVar(value="全部账号")
        app.stats_account_combo = ttk.Combobox(row, textvariable=app.stats_account_var, width=15, state="readonly")
        app.stats_account_combo.pack(side="left", padx=(0, 10))
        app.stats_account_combo.bind("<<ComboboxSelected>>", lambda _e: app._refresh_stats_view(force=True))

        ttk.Label(row, text="趋势范围:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.stats_range_var = tk.StringVar(value="最近 14 天")
        range_combo = ttk.Combobox(
            row,
            textvariable=app.stats_range_var,
            values=("最近 7 天", "最近 14 天", "最近 28 天", "所选周次", "全部日期"),
            width=11,
            state="readonly",
        )
        range_combo.pack(side="left", padx=(0, 10))
        range_combo.bind("<<ComboboxSelected>>", lambda _e: app._refresh_stats_view(force=True))

        app.stats_include_dry_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            row,
            text="含演练柱",
            variable=app.stats_include_dry_var,
            style="Card.TCheckbutton",
            command=lambda: app._refresh_stats_view(force=True),
        ).pack(side="left", padx=(0, 8))

        ttk.Button(row, text="打开数据目录", style="Compact.TButton", command=lambda: open_directory(Path(app.cfg.storage.data_dir))).pack(side="right", padx=(6, 0))
        ttk.Button(row, text="复制 Markdown", style="Compact.TButton", command=app._copy_markdown_report).pack(side="right", padx=(6, 0))
        ttk.Button(row, text="刷新", style="Accent.TButton", command=lambda: app._refresh_stats_view(force=True)).pack(side="right")

        # 4 KPI Cards
        kpi_row = ttk.Frame(self, style="App.TFrame")
        kpi_row.pack(fill="x", pady=(0, 12))
        for i in range(4):
            kpi_row.columnconfigure(i, weight=1, uniform="stats_kpi")

        self.kpi_total_var = tk.StringVar(value="0")
        self.kpi_total_sub_var = tk.StringVar(value="基础 0 / 额外 0")
        self.kpi_rate_var = tk.StringVar(value="暂无数据")
        self.kpi_rate_sub_var = tk.StringVar(value="成功 0 / 失败 0")
        self.kpi_multi_var = tk.StringVar(value="0 次")
        self.kpi_multi_sub_var = tk.StringVar(value="平均间隔：暂无数据")
        self.kpi_score_var = tk.StringVar(value="暂无数据")
        self.kpi_score_sub_var = tk.StringVar(value="仅显示真实快照")

        for idx, (label, val_var, sub_var, accent) in enumerate(
            (
                ("本周正式提交", self.kpi_total_var, self.kpi_total_sub_var, False),
                ("正式成功率", self.kpi_rate_var, self.kpi_rate_sub_var, False),
                ("三维度评定", self.kpi_multi_var, self.kpi_multi_sub_var, False),
                ("本周官方积分", self.kpi_score_var, self.kpi_score_sub_var, True),
            )
        ):
            card = MetricCard(kpi_row, p, label, val_var, sub_var=sub_var, accent=accent, padding=(14, 10))
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))
            self._cards.append(card)

        # Dual Vector Charts
        charts_row = ttk.Frame(self, style="App.TFrame")
        charts_row.pack(fill="x", pady=(0, 12))
        charts_row.columnconfigure(0, weight=1, uniform="chart_col")
        charts_row.columnconfigure(1, weight=1, uniform="chart_col")

        daily_card = CardFrame(charts_row, p, padding=(12, 10))
        daily_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._cards.append(daily_card)
        d_hdr = ttk.Frame(daily_card.inner, style="Card.TFrame")
        d_hdr.pack(fill="x", pady=(0, 4))
        ttk.Label(d_hdr, text="每日评定趋势图", style="CardTitle.TLabel").pack(side="left")
        self._dry_badge_var = tk.StringVar(value="演练记录: 0 次")
        self._dry_badge = StatusBadge(d_hdr, p, textvariable=self._dry_badge_var, tone="neutral")
        self._dry_badge.pack(side="right")

        self.daily_chart = DailyTrendChart(daily_card.inner, p, app._timers, height=205)
        self.daily_chart.pack(fill="both", expand=True)

        score_card = CardFrame(charts_row, p, padding=(12, 10))
        score_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._cards.append(score_card)
        s_hdr = ttk.Frame(score_card.inner, style="Card.TFrame")
        s_hdr.pack(fill="x", pady=(0, 4))
        ttk.Label(s_hdr, text="积分变化图（按 ISO 周快照）", style="CardTitle.TLabel").pack(side="left")
        ttk.Label(s_hdr, text="仅真实快照", style="CardMuted.TLabel").pack(side="right")

        self.score_chart = ScoreTrendChart(score_card.inner, p, app._timers, height=205)
        self.score_chart.pack(fill="both", expand=True)

        # Weekly Report Summary Card
        summary_card = CardFrame(self, p, padding=(12, 10))
        summary_card.pack(fill="both", expand=True)
        self._cards.append(summary_card)
        shdr = ttk.Frame(summary_card.inner, style="Card.TFrame")
        shdr.pack(fill="x", pady=(0, 6))
        ttk.Label(shdr, text="周报摘要（与 CLI / Markdown 口径一致）", style="CardTitle.TLabel").pack(side="left")
        ttk.Button(shdr, text="查看历史明细 →", style="Compact.TButton", command=lambda: app.show_page("history")).pack(side="right")

        sum_wrap = tk.Frame(summary_card.inner, bg=p.border, bd=0)
        sum_wrap.pack(fill="both", expand=True)
        self._sum_wrap = sum_wrap

        app.stats_summary_text = ScrolledText(
            sum_wrap,
            height=9,
            wrap="word",
            state="disabled",
            font=(MONO_FAMILY, 9),
            bg=p.bg_input,
            fg=p.text_primary,
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        app.stats_summary_text.pack(fill="both", expand=True, padx=1, pady=1)

    def refresh_charts_and_report(self, *, selected_week: str, filter_uid: str | None, records: list | None = None) -> None:
        app = self.app
        report = app.store.build_weekly_report(week_id=selected_week, user_id=filter_uid)
        plain = format_weekly_report(report, markdown=False)
        app._last_markdown = format_weekly_report(report, markdown=True)

        app.stats_summary_text.config(state="normal")
        app.stats_summary_text.delete("1.0", "end")
        app.stats_summary_text.insert("1.0", plain)
        app.stats_summary_text.config(state="disabled")

        # KPI cards
        self.kpi_total_var.set(str(report.total_count))
        self.kpi_total_sub_var.set(f"基础 {report.base_count} / 额外 {report.extra_count}")
        if (report.success_count + report.failed_count) > 0:
            self.kpi_rate_var.set(f"{report.success_rate:.1f}%")
        else:
            self.kpi_rate_var.set("暂无数据")
        self.kpi_rate_sub_var.set(f"成功 {report.success_count} / 失败 {report.failed_count}")
        self.kpi_multi_var.set(f"{report.multi_dim_count} 次")
        avg_w = f"{report.avg_wait_sec:.1f}s" if report.avg_wait_sec is not None else "暂无数据"
        self.kpi_multi_sub_var.set(f"平均间隔：{avg_w}")
        self._dry_badge_var.set(f"演练记录: {report.dry_run_count} 次")

        if report.api_weekly_scores:
            if len(report.api_weekly_scores) == 1:
                only_val = next(iter(report.api_weekly_scores.values()))
                self.kpi_score_var.set(f"{only_val:g}")
            else:
                self.kpi_score_var.set(f"{len(report.api_weekly_scores)} 账号")
            if report.api_period_scores:
                if len(report.api_period_scores) == 1:
                    only_p = next(iter(report.api_period_scores.values()))
                    self.kpi_score_sub_var.set(f"本期累计：{only_p:g}")
                else:
                    self.kpi_score_sub_var.set(f"含本期累计 {len(report.api_period_scores)} 账号")
            else:
                self.kpi_score_sub_var.set("本期累计：暂无数据")
        else:
            self.kpi_score_var.set("暂无数据")
            self.kpi_score_sub_var.set("无该周真实快照")

        # Build daily trend bars using indexed date/week lookups (avoids scanning 50k rows)
        include_dry = bool(app.stats_include_dry_var.get())
        range_label = app.stats_range_var.get()
        today_dt = now_cst().date()

        if records is not None:
            scoped_recs = [r for r in records if (not filter_uid or r.user_id == filter_uid)]
        elif range_label in {"最近 7 天", "最近 14 天", "最近 28 天"}:
            days_n = int(range_label.split()[1])
            target_dates = [(today_dt - timedelta(days=off)).isoformat() for off in range(days_n)]
            scoped_recs = app.store.get_records_for_dates(target_dates, user_id=filter_uid)
        elif range_label == "所选周次":
            scoped_recs = [r for r, _iv in app.store.query_records(week_id=selected_week, user_id=filter_uid)]
        else:
            scoped_recs = [r for r, _iv in app.store.query_records(user_id=filter_uid)]

        by_date: dict[str, list[int]] = {}  # [base, extra, dry]
        for rec in scoped_recs:
            if not rec.date_cst:
                continue
            if range_label == "所选周次" and rec.week_id != selected_week:
                continue
            bucket = by_date.setdefault(rec.date_cst, [0, 0, 0])
            if rec.dry_run:
                if include_dry:
                    bucket[2] += 1
            elif rec.success:
                if rec.task_kind == "extra":
                    bucket[1] += 1
                else:
                    bucket[0] += 1

        bar_points: list[DailyBarPoint] = []
        if range_label in {"最近 7 天", "最近 14 天", "最近 28 天"}:
            days_n = int(range_label.split()[1])
            for offset in range(days_n - 1, -1, -1):
                d_str = (today_dt - timedelta(days=offset)).isoformat()
                b, e, dry = by_date.get(d_str, [0, 0, 0])
                bar_points.append(DailyBarPoint(d_str, b, e, dry))
            if not any(pt.base_count or pt.extra_count or pt.dry_count for pt in bar_points):
                bar_points = []
        else:
            for d_str in sorted(by_date.keys()):
                b, e, dry = by_date[d_str]
                if b or e or dry:
                    bar_points.append(DailyBarPoint(d_str, b, e, dry))

        self.daily_chart.set_data(bar_points)

        # Build weekly score line chart STRICTLY from persisted snapshots
        score_points: list[ScoreLinePoint] = []
        try:
            state = app.store.load_state()
            accounts_map = state.get("accounts", {})
            per_week: dict[str, tuple[list[float], list[float]]] = {}
            for uid, acc in accounts_map.items():
                if not isinstance(acc, dict):
                    continue
                if filter_uid and uid != filter_uid:
                    continue
                snaps = acc.get("weekly_score_snapshots")
                if not isinstance(snaps, dict):
                    continue
                for wk_id, entry in snaps.items():
                    if not isinstance(entry, dict):
                        continue
                    ws = entry.get("weekly_score")
                    ps = entry.get("period_score")
                    w_list, p_list = per_week.setdefault(str(wk_id), ([], []))
                    if isinstance(ws, (int, float)) and not isinstance(ws, bool):
                        w_list.append(float(ws))
                    if isinstance(ps, (int, float)) and not isinstance(ps, bool):
                        p_list.append(float(ps))
            for wk_id in sorted(per_week.keys())[-12:]:
                w_list, p_list = per_week[wk_id]
                w_val = sum(w_list) / len(w_list) if w_list else None
                p_val = sum(p_list) / len(p_list) if p_list else None
                if w_val is not None or p_val is not None:
                    score_points.append(ScoreLinePoint(wk_id, w_val, p_val))
        except Exception:
            score_points = []

        self.score_chart.set_data(score_points)

    def hide_tooltips(self) -> None:
        self.daily_chart.hide_tooltip()
        self.score_chart.hide_tooltip()

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        self._dry_badge.apply_theme(palette)
        self.daily_chart.apply_theme(palette)
        self.score_chart.apply_theme(palette)
        self._sum_wrap.configure(bg=palette.border)
        self.app.stats_summary_text.configure(bg=palette.bg_input, fg=palette.text_primary)
