"""Page 3: 评定日历 (Calendar) — 28-day vectorized Canvas, hover tooltip, plan source, confirm bulk edits."""

from __future__ import annotations

import logging
import sys
import tkinter as tk
from datetime import date
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import TYPE_CHECKING

from ...config import (
    apply_validated_updates,
    get_active_account,
    resolve_account_scope,
    resolve_effective_target_score,
    save_app_config,
)
from ...storage import EvaluationRecord, format_interval_label, now_cst
from ...strategy import RatingStrategy
from ...target_planner import (
    ObservedDailyRate,
    TargetPlanResult,
    estimate_observed_daily_pts,
    evaluate_target_progress,
    plan_period_for_target,
)
from ..lifecycle import rounded_rect_points, safe_copy
from ..theme import FONT_FAMILY, MONO_FAMILY, ThemePalette
from ..widgets import CardFrame, HoverTooltip, StatusBadge

if TYPE_CHECKING:
    from ..app import NcmpGuiApp

logger = logging.getLogger("ncmp_auto.gui")


def _get_messagebox():
    mod = sys.modules.get("ncmp_auto.gui")
    if mod is not None and hasattr(mod, "messagebox"):
        return getattr(mod, "messagebox")
    return messagebox


class CalendarPage(ttk.Frame):
    """4-week evaluation calendar with unified status colors, tooltips, and bulk-edit confirmations."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []
        self._legend_dots: list[tuple[tk.Label, str]] = []
        self._tooltip = HoverTooltip(self, app._timers, p)
        self._cell_tooltips: dict[tuple[int, int], str] = {}

        # Top toolbar card
        top_card = CardFrame(self, p, padding=(12, 10))
        top_card.pack(fill="x", pady=(0, 10))
        self._cards.append(top_card)

        row1 = ttk.Frame(top_card.inner, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 6))

        ttk.Button(row1, text="◀ 上一期", style="Compact.TButton", command=lambda: self.shift_period(-1)).pack(side="left", padx=(0, 6))
        app.cal_period_title_var = tk.StringVar(value="第 1 期")
        ttk.Label(row1, textvariable=app.cal_period_title_var, style="CardTitle.TLabel").pack(side="left", padx=(2, 6))
        ttk.Button(row1, text="下一期 ▶", style="Compact.TButton", command=lambda: self.shift_period(1)).pack(side="left", padx=(0, 6))
        ttk.Button(row1, text="回到本期", style="Compact.TButton", command=self.reset_period).pack(side="left")

        ttk.Button(row1, text="重置未完成日", style="Compact.TButton", command=self.clear_period_plan_action).pack(side="right", padx=(6, 0))
        ttk.Button(row1, text="全部设为打分", style="Compact.TButton", command=self.set_period_all_rate_action).pack(side="right", padx=(6, 0))
        ttk.Button(
            row1,
            text="按随机策略生成本期计划",
            command=self.generate_random_period_plan_action,
            style="Accent.TButton",
        ).pack(side="right")

        row2 = ttk.Frame(top_card.inner, style="Card.TFrame")
        row2.pack(fill="x", pady=(0, 6))
        ttk.Label(row2, text="编辑范围:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.cal_scope_var = tk.StringVar(value="当前账号")
        app.cal_scope_combo = ttk.Combobox(
            row2,
            textvariable=app.cal_scope_var,
            values=("当前账号", "全局默认计划"),
            state="readonly",
            width=14,
        )
        app.cal_scope_combo.pack(side="left", padx=(0, 10))
        app.cal_scope_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_view())

        app.cal_plan_source_var = tk.StringVar(value="计划来源：单账号默认")
        self._source_badge = StatusBadge(row2, p, textvariable=app.cal_plan_source_var, tone="info")
        self._source_badge.pack(side="left", padx=(0, 12))

        # Unified color legend
        legend = ttk.Frame(row2, style="Card.TFrame")
        legend.pack(side="right")
        self._legend_items = (
            ("已完成", "success"),
            ("休息/跳过", "warning"),
            ("必评", "info"),
            ("计划评", "neutral"),
            ("异常/待核对", "danger"),
        )
        for text, tone in self._legend_items:
            dot = tk.Label(legend, text="●", font=(FONT_FAMILY, 9), bg=p.bg_card, fg=self._tone_fg(p, tone))
            dot.pack(side="left", padx=(6, 1))
            ttk.Label(legend, text=text, style="CardMuted.TLabel").pack(side="left")
            self._legend_dots.append((dot, tone))

        # Target period score bar (directly editable & persisted in config)
        row3 = ttk.Frame(top_card.inner, style="Card.TFrame")
        row3.pack(fill="x")
        ttk.Label(row3, text="本期目标分数:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.cal_target_score_var = tk.StringVar(value=f"{app.cfg.strategy.target_period_score:g}")
        target_entry = ttk.Entry(row3, textvariable=app.cal_target_score_var, width=8)
        target_entry.pack(side="left")
        target_entry.bind("<Return>", lambda _e: self.save_target_score_action())
        ttk.Label(row3, text="分", style="CardSub.TLabel").pack(side="left", padx=(3, 8))
        ttk.Button(row3, text="保存目标", style="Compact.TButton", command=self.save_target_score_action).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(
            row3,
            text="按目标分数规划",
            command=self.open_target_plan_dialog,
            style="Accent.TButton",
        ).pack(side="left", padx=(0, 10))
        ttk.Label(
            row3,
            text="（自定义本期目标积分，保存后同步配置并作为日历达标提示与随机休息护栏基准）",
            style="CardMuted.TLabel",
        ).pack(side="left")

        # Summary strip
        sum_card = CardFrame(self, p, padding=(12, 8))
        sum_card.pack(fill="x", pady=(0, 10))
        self._cards.append(sum_card)
        app.cal_summary_var = tk.StringVar(value="暂无数据")
        ttk.Label(sum_card.inner, textvariable=app.cal_summary_var, style="CardSub.TLabel", wraplength=900).pack(anchor="w")

        # Dynamic replanning warning row (hidden when on track)
        self._replan_row = ttk.Frame(sum_card.inner, style="Card.TFrame")
        self._replan_msg_var = tk.StringVar(value="")
        ttk.Label(self._replan_row, textvariable=self._replan_msg_var, style="CardSub.TLabel", foreground=p.warning_fg).pack(
            side="left", padx=(0, 10)
        )
        ttk.Button(
            self._replan_row,
            text="一键动态重排剩余日期",
            style="Accent.TButton",
            command=self.replan_remaining_action,
        ).pack(side="left")

        # Main split: Left 28-day canvas, Right detail panel
        split = ttk.Frame(self, style="App.TFrame")
        split.pack(fill="both", expand=True)
        split.columnconfigure(0, weight=13)
        split.columnconfigure(1, weight=10)
        split.rowconfigure(0, weight=1)

        grid_card = CardFrame(split, p, padding=(10, 10))
        grid_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self._cards.append(grid_card)
        ttk.Label(
            grid_card.inner,
            text="本期评定日历（4 周 / 28 天 · 悬停查看详情 · 点击未来日期切换打分/休息）",
            style="CardTitle.TLabel",
        ).pack(anchor="w", pady=(0, 6))

        app.cal_canvas = tk.Canvas(
            grid_card.inner,
            bg=p.bg_card,
            highlightthickness=0,
            borderwidth=0,
        )
        app.cal_canvas.pack(fill="both", expand=True)

        app._cal_col_headers = [
            app.cal_canvas.create_text(0, 0, text=label, font=(FONT_FAMILY, 9, "bold"), fill=p.text_secondary, anchor="center")
            for label in ("周次", "周一", "周二", "周三", "周四", "周五", "周六", "周日")
        ]
        app._cal_row_headers = [
            app.cal_canvas.create_text(0, 0, text=f"第{w + 1}周", font=(FONT_FAMILY, 9), fill=p.text_secondary, anchor="center")
            for w in range(4)
        ]

        app._cal_cells = {}
        app._cal_cell_bounds = {}
        for w in range(4):
            for d in range(7):
                rect_id = app.cal_canvas.create_polygon(
                    rounded_rect_points(0, 0, 20, 20, 6),
                    smooth=True,
                    fill=p.bg_card,
                    outline=p.border,
                    width=1,
                )
                date_id = app.cal_canvas.create_text(0, 0, text="", font=(FONT_FAMILY, 8, "bold"), fill=p.text_primary, anchor="nw")
                status_id = app.cal_canvas.create_text(0, 0, text="", font=(FONT_FAMILY, 8), fill=p.text_secondary, anchor="center")
                extra_id = app.cal_canvas.create_text(0, 0, text="", font=(FONT_FAMILY, 7), fill=p.text_muted, anchor="center")
                app._cal_cells[(w, d)] = {
                    "rect_id": rect_id,
                    "date_id": date_id,
                    "status_id": status_id,
                    "extra_id": extra_id,
                    "date_str": "",
                    "sig": None,
                }

        app.cal_canvas.bind("<Configure>", self._layout_canvas)
        app.cal_canvas.bind("<Button-1>", self._on_canvas_click)
        app.cal_canvas.bind("<Motion>", self._on_canvas_motion)
        app.cal_canvas.bind("<Leave>", self._on_canvas_leave)
        self._layout_canvas()

        # Right: selected day detail & 3D breakdown
        detail_card = CardFrame(split, p, padding=(12, 10))
        detail_card.grid(row=0, column=1, sticky="nsew")
        self._cards.append(detail_card)

        ttk.Label(detail_card.inner, text="当日评定明细与三维度输出", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 6))
        app.cal_day_header_var = tk.StringVar(value="请选择左侧日期")
        ttk.Label(detail_card.inner, textvariable=app.cal_day_header_var, style="CardSub.TLabel", wraplength=340).pack(anchor="w", pady=(0, 8))

        day_btns = ttk.Frame(detail_card.inner, style="Card.TFrame")
        day_btns.pack(fill="x", pady=(0, 8))
        ttk.Button(day_btns, text="设为打分", style="Compact.TButton", command=lambda: self.set_selected_day_mode("manual_rate")).pack(side="left", padx=(0, 4))
        ttk.Button(day_btns, text="设为休息", style="Compact.TButton", command=lambda: self.set_selected_day_mode("manual_skip")).pack(side="left", padx=(0, 4))
        ttk.Button(day_btns, text="恢复自动", style="Compact.TButton", command=lambda: self.set_selected_day_mode(None)).pack(side="left", padx=(0, 4))
        ttk.Button(day_btns, text="复制明细", style="Compact.TButton", command=self.copy_day_detail).pack(side="right")

        detail_wrap = tk.Frame(detail_card.inner, bg=p.border, bd=0)
        detail_wrap.pack(fill="both", expand=True)
        self._detail_wrap = detail_wrap

        app.cal_day_text = ScrolledText(
            detail_wrap,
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
        app.cal_day_text.pack(fill="both", expand=True, padx=1, pady=1)

    @staticmethod
    def _tone_fg(p: ThemePalette, tone: str) -> str:
        return {
            "success": p.success_fg,
            "warning": p.warning_fg,
            "info": p.info_fg,
            "danger": p.danger_fg,
        }.get(tone, p.text_muted)

    def _layout_canvas(self, event: tk.Event | None = None) -> None:
        app = self.app
        if app._destroyed or not app._cal_cells:
            return
        w_px = int(event.width) if event is not None else max(app.cal_canvas.winfo_width(), 520)
        h_px = int(event.height) if event is not None else max(app.cal_canvas.winfo_height(), 360)
        if w_px < 120 or h_px < 120 or (w_px, h_px) == app._cal_canvas_size:
            return
        app._cal_canvas_size = (w_px, h_px)

        label_col_w = 50.0
        header_h = 28.0
        pad = 4.0
        cell_w = max(44.0, (w_px - label_col_w - pad * 8) / 7.0)
        cell_h = max(46.0, (h_px - header_h - pad * 5) / 4.0)

        app.cal_canvas.coords(app._cal_col_headers[0], label_col_w / 2.0, header_h / 2.0)
        for d in range(7):
            cx = label_col_w + pad + d * (cell_w + pad) + cell_w / 2.0
            app.cal_canvas.coords(app._cal_col_headers[d + 1], cx, header_h / 2.0)

        app._cal_cell_bounds = {}
        for w in range(4):
            y0 = header_h + pad + w * (cell_h + pad)
            y1 = y0 + cell_h
            app.cal_canvas.coords(app._cal_row_headers[w], label_col_w / 2.0, (y0 + y1) / 2.0)
            for d in range(7):
                x0 = label_col_w + pad + d * (cell_w + pad)
                x1 = x0 + cell_w
                app._cal_cell_bounds[(w, d)] = (x0, y0, x1, y1)
                cell = app._cal_cells[(w, d)]
                app.cal_canvas.coords(int(cell["rect_id"]), *rounded_rect_points(x0, y0, x1, y1, 8))  # type: ignore[arg-type]
                app.cal_canvas.coords(int(cell["date_id"]), x0 + 7, y0 + 6)  # type: ignore[arg-type]
                app.cal_canvas.coords(int(cell["status_id"]), (x0 + x1) / 2.0, (y0 + y1) / 2.0 + 4)  # type: ignore[arg-type]
                app.cal_canvas.coords(int(cell["extra_id"]), (x0 + x1) / 2.0, y1 - 12)  # type: ignore[arg-type]

    def _hit_test(self, x: float, y: float) -> tuple[int, int] | None:
        for key, (x0, y0, x1, y1) in self.app._cal_cell_bounds.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return key
        return None

    def _on_canvas_click(self, event: tk.Event) -> None:
        self._tooltip.hide()
        hit = self._hit_test(event.x, event.y)
        if hit is not None:
            date_str = str(self.app._cal_cells[hit].get("date_str") or "")
            if date_str:
                self.on_day_clicked(date_str, toggle=True)

    def _on_canvas_motion(self, event: tk.Event) -> None:
        hit = self._hit_test(event.x, event.y)
        cursor = "hand2" if hit is not None else ""
        if self.app.cal_canvas.cget("cursor") != cursor:
            self.app.cal_canvas.configure(cursor=cursor)
        if hit is not None:
            tip = self._cell_tooltips.get(hit, "")
            if tip:
                self._tooltip.schedule(tip, event.x_root, event.y_root, delay_ms=150)
                return
        self._tooltip.hide()

    def _on_canvas_leave(self, _event: tk.Event | None = None) -> None:
        self.app.cal_canvas.configure(cursor="")
        self._tooltip.hide()

    def hide_tooltip(self) -> None:
        self._tooltip.hide()

    def current_scope(self) -> tuple[str | None, tuple[str, ...], str | None, bool, bool]:
        if hasattr(self.app, "cal_scope_var") and self.app.cal_scope_var.get() == "全局默认计划":
            return None, (), None, False, True
        scope = resolve_account_scope(self.app.cfg)
        return scope.plan_scope, scope.legacy_plan_scopes, scope.record_user_id, scope.strict_empty, False

    def shift_period(self, delta: int) -> None:
        self.app._calendar_period_offset += int(delta)
        window = self.app.store.get_period_window(offset=self.app._calendar_period_offset)
        today_str = now_cst().strftime("%Y-%m-%d")
        all_dates = [d for week in window.weeks for d in week]
        self.app._selected_calendar_date = today_str if today_str in all_dates else all_dates[0]
        self.refresh_view()

    def reset_period(self) -> None:
        self.app._calendar_period_offset = 0
        self.app._selected_calendar_date = now_cst().strftime("%Y-%m-%d")
        self.refresh_view()

    def on_day_clicked(self, date_str: str, *, toggle: bool = True) -> None:
        if not date_str:
            return
        self.app._selected_calendar_date = date_str
        today_str = now_cst().strftime("%Y-%m-%d")
        plan_scope, legacy_scopes, rec_uid, strict_empty, is_global = self.current_scope()
        completed = set() if is_global else self.app.store.get_completed_dates(user_id=rec_uid, strict_empty=strict_empty)
        if toggle and date_str >= today_str and date_str not in completed:
            cur_mode, _src = self.app.store.get_day_plan_detail(
                date_str,
                account_scope=plan_scope,
                legacy_scopes=legacy_scopes,
            )
            next_mode = "manual_rate" if cur_mode in {"manual_skip", "auto_skip"} else "manual_skip"
            self.app.store.set_day_plan(date_str, next_mode, account_scope=plan_scope)
        self.refresh_view()

    def set_selected_day_mode(self, mode: str | None) -> None:
        date_str = self.app._selected_calendar_date
        if not date_str:
            return
        plan_scope, _legacy, _uid, _strict, _is_global = self.current_scope()
        self.app.store.set_day_plan(date_str, mode, account_scope=plan_scope)
        self.refresh_view()
        self.app.show_toast(f"已更新 {date_str} 计划", tone="success")

    def _scope_human_label(self, is_global: bool) -> str:
        if is_global:
            return "全局默认计划"
        active_acc = get_active_account(self.app.cfg)
        if len(self.app.cfg.accounts) > 1 and active_acc is not None:
            return f"账号专属计划（{active_acc.name}）"
        return "单账号默认计划"

    def generate_random_period_plan_action(self) -> None:
        window = self.app.store.get_period_window(offset=self.app._calendar_period_offset)
        plan_scope, legacy_scopes, rec_uid, strict_empty, is_global = self.current_scope()
        scope_text = self._scope_human_label(is_global)
        mb = _get_messagebox()
        confirmed = mb.askyesno(
            "确认修改整期计划",
            f"确定要按随机策略重新生成「第 {window.period_index} 期」（{window.start_date} ~ {window.end_date}）的计划吗？\n\n"
            f"目标范围：{scope_text}\n"
            "仅会覆盖今天及未来未完成的日期，不会影响已完成的历史记录。",
            parent=self.app.root,
        )
        if not confirmed:
            return

        today_str = now_cst().strftime("%Y-%m-%d")
        completed = set() if is_global else self.app.store.get_completed_dates(user_id=rec_uid, strict_empty=strict_empty)
        eff_plan = self.app.store.get_calendar_plan(account_scope=plan_scope, legacy_scopes=legacy_scopes)
        past_skips = {
            d for d, m in eff_plan.items() if m in {"manual_skip", "auto_skip"}
        } | set(self.app.store.get_skipped_days(account_scope=plan_scope, legacy_scopes=legacy_scopes).keys())
        strategy = RatingStrategy(self.app.cfg.strategy)
        plan = strategy.generate_period_plan(
            window.weeks,
            completed_dates=completed,
            existing_past_skips=past_skips,
            today_str=today_str,
            force_enable=True,
        )
        self.app.store.set_bulk_day_plans(plan, account_scope=plan_scope)
        skip_cnt = sum(1 for v in plan.values() if v == "auto_skip")
        rate_cnt = sum(1 for v in plan.values() if v == "auto_rate")
        logger.info(
            "已生成第 %d 期随机评定计划 [%s]: 计划打分 %d 天, 随机休息 %d 天 (每周最多休 %d 天)",
            window.period_index,
            scope_text,
            rate_cnt,
            skip_cnt,
            strategy.max_skip_days_per_week,
        )
        self.refresh_view()
        self.app.show_toast(f"已生成第 {window.period_index} 期计划（休 {skip_cnt} 天）", tone="success")

    def default_daily_pts(self) -> int:
        """Project-wide daily points estimate (same formula as the qualification guard)."""
        s = self.app.cfg.strategy
        return 8 + (min(15, max(0, s.extra_daily_limit)) if s.enable_extra else 0)

    def _active_target_score(self) -> float:
        _plan_scope, _legacy, _uid, _strict, is_global = self.current_scope()
        if is_global:
            return max(1.0, float(self.app.cfg.strategy.target_period_score))
        return resolve_effective_target_score(self.app.cfg)

    def observed_daily_pts(self) -> ObservedDailyRate:
        """Compute empirical daily score rate for the displayed period from synced samples."""
        app = self.app
        window = app.store.get_period_window(offset=app._calendar_period_offset)
        _plan_scope, _legacy, rec_uid, strict_empty, is_global = self.current_scope()
        if is_global or strict_empty or not rec_uid:
            return ObservedDailyRate(None, 0, 0.0, 0, "样本不足，沿用公式估算")
        period_dates = {d for wk in window.weeks for d in wk}
        samples = app.store.get_period_score_samples(rec_uid, period_index=window.period_index)
        completed = app.store.get_completed_dates(user_id=rec_uid)
        return estimate_observed_daily_pts(
            samples,
            completed_dates=completed,
            period_dates=period_dates,
            period_index=window.period_index,
        )

    def replan_remaining_action(self) -> TargetPlanResult | None:
        """One-click dynamic replanning using observed rate (when available) else formula estimate."""
        target = self._active_target_score()
        obs = self.observed_daily_pts()
        daily = obs.rate if obs.rate is not None else float(self.default_daily_pts())
        return self.apply_target_plan(target, daily, 1)

    def build_target_plan(
        self,
        target_score: float,
        daily_pts: float,
        buffer_days: int = 1,
    ) -> tuple[TargetPlanResult, str]:
        """Compute (without saving) a plan for the displayed period; returns (result, score source label)."""
        app = self.app
        offset = app._calendar_period_offset
        window = app.store.get_period_window(offset=offset)
        plan_scope, legacy_scopes, rec_uid, strict_empty, is_global = self.current_scope()
        today_str = now_cst().strftime("%Y-%m-%d")
        completed = set() if (is_global or strict_empty) else app.store.get_completed_dates(user_id=rec_uid)
        period_dates = {d for wk in window.weeks for d in wk}

        official, official_idx = (None, None) if (is_global or strict_empty) else app.store.get_account_period_score(rec_uid)
        if official is not None and (official_idx == window.period_index or (official_idx is None and offset == 0)):
            current = float(official)
            source = "官方本期积分"
        else:
            done_in_period = sum(1 for d in period_dates if d in completed)
            current = done_in_period * float(daily_pts)
            source = f"按已完成 {done_in_period} 天估算"

        eff_plan = app.store.get_calendar_plan(account_scope=plan_scope, legacy_scopes=legacy_scopes)
        past_skips = {
            d for d, m in eff_plan.items() if d < today_str and m in {"manual_skip", "auto_skip"}
        } | set(app.store.get_skipped_days(account_scope=plan_scope, legacy_scopes=legacy_scopes).keys())
        result = plan_period_for_target(
            window.weeks,
            today_str=today_str,
            target_score=target_score,
            current_score=current,
            daily_pts=daily_pts,
            completed_dates=completed,
            past_skip_dates=past_skips,
            max_skip_per_week=int(app.cfg.strategy.max_skip_days_per_week),
            buffer_days=buffer_days,
        )
        return result, source

    @staticmethod
    def describe_target_plan(result: TargetPlanResult, source: str) -> str:
        lines = [
            f"当前积分：{result.current_score:g}（{source}）",
            f"目标积分：{result.target_score:g} · 每日预计 {result.daily_pts:g} 分",
            f"剩余可评天数：{result.remaining_days} 天 · 至少需评 {result.min_days} 天",
        ]
        if result.feasible:
            lines.append(
                f"规划：评定 {result.rate_days} 天 / 休息 {result.skip_days} 天 → 预计期末 ~{result.projected_score:g} 分"
            )
        else:
            lines.append(f"⚠ 剩余天数全评最多 ~{result.max_reachable:g} 分，无法达到目标")
        return "\n".join(lines)

    def _persist_target_score(self, target_score: float) -> None:
        app = self.app
        _plan_scope, _legacy, _uid, _strict, is_global = self.current_scope()
        active_acc = None if is_global else get_active_account(app.cfg)
        if active_acc is not None and len(app.cfg.accounts) > 1:
            active_acc.target_period_score = float(target_score)
            save_app_config(app.cfg)
            formatted = f"{target_score:g}"
            if hasattr(app, "cal_target_score_var"):
                app.cal_target_score_var.set(formatted)
            app.accounts_page.refresh_table()
            app._refresh_dashboard_cards()
            return
        updated = apply_validated_updates(
            app.cfg,
            strategy_updates={"target_period_score": float(target_score)},
        )
        save_app_config(updated)
        app.cfg = updated
        formatted = f"{updated.strategy.target_period_score:g}"
        if hasattr(app, "cal_target_score_var"):
            app.cal_target_score_var.set(formatted)
        if hasattr(app, "var_target_period_score"):
            prev_loading = getattr(app, "_loading_form", False)
            app._loading_form = True
            try:
                app.var_target_period_score.set(formatted)
            finally:
                app._loading_form = prev_loading
        app.accounts_page.refresh_table()
        app._refresh_dashboard_cards()

    def save_target_score_action(self) -> bool:
        app = self.app
        mb = _get_messagebox()
        raw = app.cal_target_score_var.get().strip() if hasattr(app, "cal_target_score_var") else ""
        try:
            target = float(raw)
            if target <= 0:
                raise ValueError("目标分数必须大于 0")
        except ValueError:
            mb.showerror("目标分数无效", "请输入大于 0 的有效目标分数。", parent=app.root)
            return False
        try:
            self._persist_target_score(target)
        except Exception as exc:
            mb.showerror("保存失败", f"保存目标分数失败：{exc}", parent=app.root)
            return False
        self.refresh_view()
        app.show_toast(f"已保存本期目标分数：{target:g} 分", tone="success")
        return True

    def apply_target_plan(
        self,
        target_score: float,
        daily_pts: float,
        buffer_days: int = 1,
    ) -> TargetPlanResult | None:
        """Confirm with the user, then save the target plan and persist target score."""
        app = self.app
        result, source = self.build_target_plan(target_score, daily_pts, buffer_days)
        window = app.store.get_period_window(offset=app._calendar_period_offset)
        plan_scope, _legacy, _uid, _strict, is_global = self.current_scope()
        scope_text = self._scope_human_label(is_global)
        mb = _get_messagebox()
        if result.remaining_days == 0:
            mb.showinfo("无可规划日期", "本期已没有今天及以后未完成的日期可规划。", parent=app.root)
            return None
        summary = self.describe_target_plan(result, source)
        if result.feasible:
            question = (
                f"按目标分数规划「第 {window.period_index} 期」（{window.start_date} ~ {window.end_date}）？\n\n"
                f"{summary}\n\n目标范围：{scope_text}\n"
                "会覆盖今天及以后未完成日期的现有设置；评定日设为「必评」，休息日仍受目标分数护栏保护，并自动保存此目标分数。"
            )
        else:
            question = (
                f"{summary}\n\n是否仍将剩余 {result.remaining_days} 天全部设为「必评」以尽量接近目标？\n"
                f"目标范围：{scope_text}"
            )
        if not mb.askyesno("确认目标分数规划", question, parent=app.root):
            return None
        app.store.set_bulk_day_plans(result.plan, account_scope=plan_scope)
        self._persist_target_score(result.target_score)
        logger.info(
            "已按目标 %g 分规划第 %d 期 [%s]: 评定 %d 天, 休息 %d 天, 预计期末 ~%g 分 (当前 %g, %s, 每日 %g 分)",
            result.target_score,
            window.period_index,
            scope_text,
            result.rate_days,
            result.skip_days,
            result.projected_score,
            result.current_score,
            source,
            result.daily_pts,
        )
        self.refresh_view()
        tone = "success" if result.feasible else "warning"
        app.show_toast(f"已规划：评 {result.rate_days} 天 / 休 {result.skip_days} 天", tone=tone)
        return result

    def open_target_plan_dialog(self) -> None:
        initial_target = self._active_target_score()
        if hasattr(self.app, "cal_target_score_var"):
            raw = self.app.cal_target_score_var.get().strip()
            try:
                parsed = float(raw)
                if parsed > 0:
                    initial_target = parsed
            except ValueError:
                pass
        TargetScoreDialog(self, self.app.palette, self, initial_target=initial_target)

    def set_period_all_rate_action(self) -> None:
        window = self.app.store.get_period_window(offset=self.app._calendar_period_offset)
        plan_scope, _legacy, rec_uid, strict_empty, is_global = self.current_scope()
        scope_text = self._scope_human_label(is_global)
        mb = _get_messagebox()
        confirmed = mb.askyesno(
            "确认整期设为打分",
            f"确定将「第 {window.period_index} 期」（{window.start_date} ~ {window.end_date}）所有未完成日期全部设为「必评」吗？\n\n"
            f"目标范围：{scope_text}",
            parent=self.app.root,
        )
        if not confirmed:
            return
        today_str = now_cst().strftime("%Y-%m-%d")
        completed = set() if is_global else self.app.store.get_completed_dates(user_id=rec_uid, strict_empty=strict_empty)
        updates = {
            d: "manual_rate"
            for week in window.weeks
            for d in week
            if d >= today_str and d not in completed
        }
        self.app.store.set_bulk_day_plans(updates, account_scope=plan_scope)
        self.refresh_view()
        self.app.show_toast(f"已将第 {window.period_index} 期 {len(updates)} 天设为必评", tone="success")

    def clear_period_plan_action(self) -> None:
        window = self.app.store.get_period_window(offset=self.app._calendar_period_offset)
        plan_scope, _legacy, rec_uid, strict_empty, is_global = self.current_scope()
        scope_text = self._scope_human_label(is_global)
        mb = _get_messagebox()
        confirmed = mb.askyesno(
            "确认重置整期计划",
            f"确定清空「第 {window.period_index} 期」（{window.start_date} ~ {window.end_date}）未完成日期的自定义设置，恢复自动规则吗？\n\n"
            f"目标范围：{scope_text}",
            parent=self.app.root,
        )
        if not confirmed:
            return
        today_str = now_cst().strftime("%Y-%m-%d")
        completed = set() if is_global else self.app.store.get_completed_dates(user_id=rec_uid, strict_empty=strict_empty)
        updates: dict[str, str | None] = {
            d: None
            for week in window.weeks
            for d in week
            if d >= today_str and d not in completed
        }
        self.app.store.set_bulk_day_plans(updates, account_scope=plan_scope)
        self.refresh_view()
        self.app.show_toast(f"已重置第 {window.period_index} 期未完成日期", tone="info")

    def copy_day_detail(self) -> None:
        content = self.app.cal_day_text.get("1.0", "end").strip()
        if not content:
            return
        safe_copy(self, content, show_popup=False)
        self.app.show_toast("当日评定明细已复制到剪贴板", tone="success")

    def refresh_view(self) -> None:
        app = self.app
        if not app._cal_cells or getattr(app, "_state_blocked", False):
            return
        p = app.palette
        window = app.store.get_period_window(offset=app._calendar_period_offset)
        plan_scope, legacy_scopes, rec_uid, strict_empty, is_global = self.current_scope()
        active_acc = get_active_account(app.cfg)
        scope_tag = "全局默认计划" if is_global else (f"账号: {active_acc.name}" if active_acc else "单账号")
        sync_label = "已与官方同步" if window.is_synced else "本地推算周期 · 检查状态后自动同步"
        app.cal_period_title_var.set(
            f"第 {window.period_index} 期（{window.start_date} ~ {window.end_date} · {scope_tag} · {sync_label}）"
        )

        # Update explicit plan source badge
        if is_global:
            app.cal_plan_source_var.set("当前来源：全局默认计划")
            self._source_badge.set_tone("warning", p)
        elif plan_scope:
            name = active_acc.name if active_acc else plan_scope
            app.cal_plan_source_var.set(f"当前来源：账号专属（{name}）· 未设日继承全局")
            self._source_badge.set_tone("info", p)
        else:
            app.cal_plan_source_var.set("当前来源：单账号默认计划")
            self._source_badge.set_tone("neutral", p)

        period_dates = {d for week in window.weeks for d in week}
        if is_global:
            records = app.store.get_records_for_dates(period_dates)
            completed_dates: set[str] = set()
        elif strict_empty:
            records = []
            completed_dates = set()
        else:
            records = app.store.get_records_for_dates(period_dates, user_id=rec_uid, strict_empty=False)
            completed_dates = app.store.get_completed_dates(user_id=rec_uid, strict_empty=False)

        records_by_date: dict[str, list[EvaluationRecord]] = {}
        for rec in records:
            records_by_date.setdefault(rec.date_cst, []).append(rec)

        skipped_days = app.store.get_skipped_days(account_scope=plan_scope, legacy_scopes=legacy_scopes)
        today_str = now_cst().strftime("%Y-%m-%d")

        if app._selected_calendar_date not in period_dates:
            app._selected_calendar_date = today_str if today_str in period_dates else window.weeks[0][0]

        done_days = 0
        done_songs = 0
        multi_dim_songs = 0
        plan_rate_days = 0
        plan_skip_days = 0
        err_days = 0
        self._cell_tooltips = {}

        for w_idx, week in enumerate(window.weeks):
            for d_idx, day_str in enumerate(week):
                cell = app._cal_cells[(w_idx, d_idx)]
                cell["date_str"] = day_str
                all_day_recs = records_by_date.get(day_str, [])
                day_recs = [r for r in all_day_recs if not r.dry_run and r.success]
                day_fail_recs = [r for r in all_day_recs if not r.dry_run and not r.success]
                day_verify_recs = [r for r in day_fail_recs if r.receipt_code == -2]
                day_dry_recs = [r for r in all_day_recs if r.dry_run]
                day_multi = sum(1 for r in day_recs if r.dimension_scores)

                plan_mode, plan_src = app.store.get_day_plan_detail(
                    day_str,
                    account_scope=plan_scope,
                    legacy_scopes=legacy_scopes,
                )
                is_inherited_global = (not is_global) and bool(plan_scope) and plan_src == "global"
                src_label = (
                    "账号专属覆盖"
                    if plan_src == "account"
                    else ("继承全局默认" if is_inherited_global else ("全局默认" if plan_src == "global" else "自动默认"))
                )

                short_date = day_str[5:]
                if day_str == today_str:
                    short_date = f"{short_date} 今天"

                bg = p.bg_card
                fg_date = p.text_primary
                fg_status = p.text_secondary
                status_txt = ""
                extra_txt = ""
                fg_extra = p.text_muted

                if (not is_global) and day_fail_recs and not day_recs and day_str not in completed_dates:
                    err_days += 1
                    bg = p.danger_bg
                    fg_date = p.danger_fg
                    fg_status = p.danger_fg
                    status_txt = "待核对" if day_verify_recs else f"异常 {len(day_fail_recs)}笔"
                    extra_txt = "点击查看明细"
                    fg_extra = p.danger_fg
                elif (not is_global) and (day_recs or day_str in completed_dates):
                    done_days += 1
                    total_n = len(day_recs)
                    done_songs += total_n
                    multi_dim_songs += day_multi
                    bg = p.success_bg
                    fg_date = p.success_fg
                    fg_status = p.success_fg
                    status_txt = f"✓ 已评 {total_n}首" if total_n else "✓ 已完成"
                    if day_fail_recs:
                        extra_txt = f"异常×{len(day_fail_recs)}"
                        fg_extra = p.danger_fg
                    elif day_multi > 0:
                        extra_txt = f"3维×{day_multi}"
                        fg_extra = p.success_fg
                    elif total_n > 0:
                        avg = sum(r.score for r in day_recs) / total_n
                        extra_txt = f"均{avg:.1f}分"
                elif day_str < today_str:
                    if plan_mode in {"manual_skip", "auto_skip"} or day_str in skipped_days:
                        bg = p.neutral_bg
                        fg_date = p.text_secondary
                        fg_status = p.text_muted
                        status_txt = "休 已跳过"
                    else:
                        bg = p.bg_surface
                        fg_date = p.text_secondary
                        fg_status = p.text_muted
                        status_txt = "- 未执行"
                else:
                    if plan_mode == "manual_skip":
                        plan_skip_days += 1
                        bg = p.warning_bg
                        fg_date = p.warning_fg
                        fg_status = p.warning_fg
                        status_txt = "全局休" if is_inherited_global else "休 手动跳过"
                        extra_txt = "点击覆盖" if is_inherited_global else "点击恢复"
                    elif plan_mode == "auto_skip":
                        plan_skip_days += 1
                        bg = p.warning_bg
                        fg_date = p.warning_fg
                        fg_status = p.warning_fg
                        status_txt = "全局随机休" if is_inherited_global else "随机休"
                        extra_txt = "点击覆盖" if is_inherited_global else "点击改打分"
                    elif plan_mode == "manual_rate":
                        plan_rate_days += 1
                        bg = p.info_bg
                        fg_date = p.info_fg
                        fg_status = p.info_fg
                        status_txt = "全局必评" if is_inherited_global else "必评"
                        extra_txt = "点击覆盖" if is_inherited_global else "点击改休息"
                    else:
                        plan_rate_days += 1
                        bg = p.bg_card
                        status_txt = "计划评"
                        extra_txt = "随机策略" if app.cfg.strategy.random_skip_enabled else "点击改休息"
                        if day_dry_recs:
                            extra_txt = f"含演练×{len(day_dry_recs)}"

                is_selected = day_str == app._selected_calendar_date
                outline_color = p.accent if is_selected else p.border
                outline_w = 2 if is_selected else 1
                sig = (bg, outline_color, outline_w, short_date, fg_date, status_txt, fg_status, extra_txt, fg_extra)
                if cell.get("sig") != sig:
                    app.cal_canvas.itemconfigure(
                        int(cell["rect_id"]),  # type: ignore[arg-type]
                        fill=bg,
                        outline=outline_color,
                        width=outline_w,
                    )
                    app.cal_canvas.itemconfigure(int(cell["date_id"]), text=short_date, fill=fg_date)  # type: ignore[arg-type]
                    app.cal_canvas.itemconfigure(int(cell["status_id"]), text=status_txt, fill=fg_status)  # type: ignore[arg-type]
                    app.cal_canvas.itemconfigure(int(cell["extra_id"]), text=extra_txt, fill=fg_extra)  # type: ignore[arg-type]
                    cell["sig"] = sig

                # Build rich hover tooltip
                dt = date.fromisoformat(day_str)
                wd = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[dt.weekday()]
                tip_lines = [
                    f"{day_str}（{wd} · 第{w_idx + 1}周）",
                    f"状态：{status_txt or '-'}",
                    f"计划来源：{src_label}",
                ]
                if day_recs:
                    b_cnt = sum(1 for r in day_recs if r.task_kind != "extra")
                    e_cnt = sum(1 for r in day_recs if r.task_kind == "extra")
                    avg = sum(r.score for r in day_recs) / len(day_recs)
                    tip_lines.append(f"正式成功：{len(day_recs)} 首（基础 {b_cnt} / 额外 {e_cnt} / 均 {avg:.1f}分）")
                    if day_multi:
                        tip_lines.append(f"三维度歌曲：{day_multi} 首")
                if day_fail_recs:
                    tip_lines.append(f"异常/待核对：{len(day_fail_recs)} 笔")
                if day_dry_recs:
                    tip_lines.append(f"演练记录：{len(day_dry_recs)} 次")
                if day_str >= today_str and day_str not in completed_dates:
                    tip_lines.append("点击可切换打分 / 休息跳过")
                self._cell_tooltips[(w_idx, d_idx)] = "\n".join(tip_lines)

        est_daily_pts = self.default_daily_pts()
        eff_cal_plan = app.store.get_calendar_plan(account_scope=plan_scope, legacy_scopes=legacy_scopes)
        official_p_score, official_p_idx = (
            (None, None) if (is_global or strict_empty) else app.store.get_account_period_score(rec_uid)
        )
        if official_p_score is not None and (official_p_idx is None or official_p_idx == window.period_index):
            future_rate_days = sum(
                1
                for wk in window.weeks
                for d_str in wk
                if d_str > today_str and eff_cal_plan.get(d_str) not in {"manual_skip", "auto_skip"}
            )
            est_period_pts = int(round(official_p_score + future_rate_days * est_daily_pts))
            pts_prefix = f"官方本期已获 {official_p_score:g} 分 · 预计期末 ~{est_period_pts} 分"
        else:
            est_period_pts = (done_days + plan_rate_days) * est_daily_pts
            pts_prefix = f"预计本期积分 ~{est_period_pts} 分"
        target_pts = self._active_target_score()
        if hasattr(app, "cal_target_score_var"):
            app.cal_target_score_var.set(f"{target_pts:g}")
        obs_rate = self.observed_daily_pts()
        calc_daily = obs_rate.rate if obs_rate.rate is not None else float(est_daily_pts)
        cur_pts = float(official_p_score) if (official_p_score is not None and (official_p_idx is None or official_p_idx == window.period_index)) else float(done_days * calc_daily)
        cur_src = "官方本期积分" if (official_p_score is not None and (official_p_idx is None or official_p_idx == window.period_index)) else f"按已完成 {done_days} 天估算"
        prog = evaluate_target_progress(
            window.weeks,
            today_str=today_str,
            target_score=target_pts,
            current_score=cur_pts,
            score_source=cur_src,
            daily_pts=calc_daily,
            completed_dates=completed_dates,
            effective_plan=eff_cal_plan,
        )
        safe_tag = "预计达标 ✓" if est_period_pts >= target_pts else f"低于目标 {target_pts:g} 分 ⚠️"
        err_part = f" | 异常 {err_days} 天" if err_days else ""
        uid_hint = "（当前账号尚未校验 UID，暂不显示历史记录） | " if strict_empty else ""
        rate_hint = f" · 实测 {obs_rate.rate:g}分/天" if obs_rate.rate is not None else ""
        app.cal_summary_var.set(
            f"{uid_hint}已评 {done_days} 天（{done_songs} 首 · 三维度 {multi_dim_songs} 首）{err_part} | "
            f"待评计划 {plan_rate_days} 天 / 计划休息 {plan_skip_days} 天 | "
            f"{pts_prefix}{rate_hint}（目标 {target_pts:g} 分 / 保级线 ~320 分 · {safe_tag}）"
        )
        if prog.needs_replan:
            self._replan_msg_var.set(
                f"⚠ 当前计划预计期末 {prog.projected_score:g} 分，低于目标 {target_pts:g} 分（剩余 {prog.remaining_days} 天可评，目前仅排 {prog.planned_rate_days} 天）。"
            )
            self._replan_row.pack(anchor="w", pady=(6, 0))
        else:
            self._replan_row.pack_forget()

        # Render right-hand detail panel for selected date
        sel_date = app._selected_calendar_date
        sel_dt = date.fromisoformat(sel_date)
        wd_cn = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[sel_dt.weekday()]
        week_num = next((i + 1 for i, wk in enumerate(window.weeks) if sel_date in wk), 1)
        sel_mode, sel_src = app.store.get_day_plan_detail(
            sel_date,
            account_scope=plan_scope,
            legacy_scopes=legacy_scopes,
        )
        sel_recs = records_by_date.get(sel_date, [])
        sel_real = [r for r in sel_recs if not r.dry_run and r.success]
        src_suffix = (
            "（继承全局默认）"
            if (not is_global and plan_scope and sel_src == "global")
            else ("（账号专属）" if (not is_global and plan_scope and sel_src == "account") else "")
        )

        if sel_real and not is_global:
            state_desc = f"已完成 {len(sel_real)} 首"
        elif sel_date in completed_dates and not is_global:
            state_desc = "已完成"
        elif sel_mode == "manual_skip":
            state_desc = f"手动休息跳过{src_suffix}"
        elif sel_mode == "auto_skip":
            state_desc = f"随机休息跳过{src_suffix}"
        elif sel_mode == "manual_rate":
            state_desc = f"手动设为必评{src_suffix}"
        elif sel_date < today_str:
            state_desc = "已跳过" if sel_date in skipped_days else "未执行"
        else:
            state_desc = f"计划自动评定{src_suffix}"

        app.cal_day_header_var.set(f"{sel_date}（{wd_cn} · 第{week_num}周） — {state_desc}")

        lines: list[str] = []
        if sel_recs:
            multi_recs = [r for r in sel_recs if r.dimension_scores]
            single_recs = [r for r in sel_recs if not r.dimension_scores]
            lines.append(
                f"当日汇总：共 {len(sel_recs)} 条（正式成功 {len(sel_real)} / 三维度 {len(multi_recs)} / 单维度 {len(single_recs)}）"
            )
            lines.append("=" * 42)
            prev_rec: EvaluationRecord | None = None
            interval_map: list[tuple[EvaluationRecord, str]] = []
            for rec in sel_recs:
                interval_map.append((rec, format_interval_label(rec, prev_rec)))
                prev_rec = rec

            if multi_recs:
                lines.append("【三维度评定歌曲】")
                for rec, iv in interval_map:
                    if not rec.dimension_scores:
                        continue
                    kind_lb = "额外" if rec.task_kind == "extra" else "基础"
                    mode_lb = " [演练]" if rec.dry_run else ""
                    res_lb = "待核对" if rec.receipt_code == -2 else ("成功" if rec.success else f"失败({rec.receipt_code})")
                    stars = "★" * max(0, min(5, rec.score)) + "☆" * max(0, 5 - rec.score)
                    lines.append(f"• [{kind_lb}]{mode_lb} 《{rec.song_name}》")
                    lines.append(f"  综合: {rec.score} 分 {stars} | {res_lb} | 间隔 {iv}")
                    dim_str = "  |  ".join(f"{k}: {v}分" for k, v in rec.dimension_scores.items())
                    lines.append(f"  维度: {dim_str}")
                    lines.append(f"  时间: {rec.timestamp_cst}")
                lines.append("")

            if single_recs:
                lines.append("【单维度评定歌曲】")
                for rec, iv in interval_map:
                    if rec.dimension_scores:
                        continue
                    kind_lb = "额外" if rec.task_kind == "extra" else "基础"
                    mode_lb = " [演练]" if rec.dry_run else ""
                    res_lb = "待核对" if rec.receipt_code == -2 else ("成功" if rec.success else f"失败({rec.receipt_code})")
                    lines.append(
                        f"• [{kind_lb}]{mode_lb} 《{rec.song_name}》 -> {rec.score} 分 ({res_lb}, 间隔 {iv}, {rec.timestamp_cst[11:]})"
                    )
        else:
            lines.append(f"当前状态：{state_desc}")
            lines.append("")
            if sel_date >= today_str:
                lines.append("操作说明：")
                lines.append("• 点击左侧日历格子即可快速切换“打分 / 休息跳过”。")
                lines.append("• 悬停在任意日期格上可快速预览当日摘要。")
                lines.append("• 修改整期计划前会弹出确认对话框，避免误操作。")
            else:
                lines.append("该日期暂无本地评定记录。")

        app.cal_day_text.config(state="normal")
        app.cal_day_text.delete("1.0", "end")
        app.cal_day_text.insert("1.0", "\n".join(lines))
        app.cal_day_text.config(state="disabled")

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        self._source_badge.apply_theme(palette)
        self._tooltip.apply_theme(palette)
        for dot, tone in self._legend_dots:
            dot.configure(bg=palette.bg_card, fg=self._tone_fg(palette, tone))
        self.app.cal_canvas.configure(bg=palette.bg_card)
        for cid in (*self.app._cal_col_headers, *self.app._cal_row_headers):
            self.app.cal_canvas.itemconfigure(cid, fill=palette.text_secondary)
        for cell in self.app._cal_cells.values():
            cell["sig"] = None
        self._detail_wrap.configure(bg=palette.border)
        self.app.cal_day_text.configure(bg=palette.bg_input, fg=palette.text_primary)
        self.refresh_view()


class TargetScoreDialog(tk.Toplevel):
    """Small modal: enter a target period score, preview the plan live, then apply it."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        page: CalendarPage,
        *,
        initial_target: float | None = None,
    ) -> None:
        super().__init__(parent)
        self._page = page
        self.title("按目标分数规划本期")
        self.configure(bg=palette.bg_card)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())

        box = ttk.Frame(self, padding=16, style="Card.TFrame")
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="输入本期想达到的积分，自动安排哪些天评定、哪些天休息", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10)
        )

        target_val = (
            float(initial_target)
            if (initial_target is not None and initial_target > 0)
            else float(page.app.cfg.strategy.target_period_score)
        )
        self.obs_rate = page.observed_daily_pts()
        self.target_var = tk.StringVar(value=f"{target_val:g}")
        self.daily_var = tk.StringVar(value=str(page.default_daily_pts()))
        self.buffer_var = tk.StringVar(value="1")
        fields = (
            ("目标分数：", self.target_var),
            ("每日预计得分：", self.daily_var),
            ("安全余量（多评天数）：", self.buffer_var),
        )
        for i, (label, var) in enumerate(fields, start=1):
            ttk.Label(box, text=label, style="CardSub.TLabel").grid(row=i, column=0, sticky="w", pady=3)
            ttk.Entry(box, textvariable=var, width=12).grid(row=i, column=1, sticky="w", pady=3)
            var.trace_add("write", lambda *_a: self._update_preview())

        obs_row = ttk.Frame(box, style="Card.TFrame")
        obs_row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 2))
        ttk.Label(obs_row, text=f"日均参考：{self.obs_rate.source_label}", style="CardMuted.TLabel").pack(side="left", padx=(0, 8))
        if self.obs_rate.rate is not None:
            ttk.Button(
                obs_row,
                text=f"采用实测 ({self.obs_rate.rate:g}分/天)",
                style="Compact.TButton",
                command=lambda r=self.obs_rate.rate: self.daily_var.set(f"{r:g}"),
            ).pack(side="left")

        self.preview_var = tk.StringVar(value="")
        ttk.Label(box, textvariable=self.preview_var, style="CardSub.TLabel", wraplength=380, justify="left").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 4)
        )
        ttk.Label(
            box,
            text="说明：积分按「每日预计得分」估算，实际以官方结算为准；建议先「检查状态」同步官方本期积分。",
            style="CardMuted.TLabel",
            wraplength=380,
            justify="left",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(0, 10))

        btns = ttk.Frame(box, style="Card.TFrame")
        btns.grid(row=7, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="应用到日历", style="Accent.TButton", command=self._apply).pack(side="right", padx=(0, 6))

        self.bind("<Escape>", lambda _e: self.destroy())
        self._update_preview()
        self.update_idletasks()
        top = parent.winfo_toplevel()
        x = top.winfo_rootx() + max((top.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = top.winfo_rooty() + max((top.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")
        try:
            self.grab_set()
        except tk.TclError:  # window not viewable yet (e.g. hidden root in tests)
            pass

    def _read_inputs(self) -> tuple[float, float, int]:
        try:
            target = float(self.target_var.get().strip())
            daily = float(self.daily_var.get().strip())
            buffer_days = int(self.buffer_var.get().strip() or "0")
        except ValueError as exc:
            raise ValueError("请输入有效数字") from exc
        if target <= 0 or daily <= 0:
            raise ValueError("目标分数和每日预计得分必须大于 0")
        if not 0 <= buffer_days <= 7:
            raise ValueError("安全余量需在 0~7 天之间")
        return target, daily, buffer_days

    def _update_preview(self) -> None:
        try:
            target, daily, buffer_days = self._read_inputs()
            result, source = self._page.build_target_plan(target, daily, buffer_days)
            self.preview_var.set(self._page.describe_target_plan(result, source))
        except Exception as exc:  # preview must never crash the dialog
            self.preview_var.set(f"⚠ {exc}")

    def _apply(self) -> None:
        try:
            target, daily, buffer_days = self._read_inputs()
        except ValueError as exc:
            self.preview_var.set(f"⚠ {exc}")
            return
        if self._page.apply_target_plan(target, daily, buffer_days) is not None:
            self.destroy()
