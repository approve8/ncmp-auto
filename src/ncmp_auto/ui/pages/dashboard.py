"""Page 1: 首页控制台 (Dashboard) — summary cards, task controls, progress, last run, live logs."""

from __future__ import annotations

import tkinter as tk
from collections import deque
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from typing import TYPE_CHECKING, Callable, Sequence

from ..lifecycle import safe_copy
from ..theme import FONT_FAMILY, MONO_FAMILY, ThemePalette
from ..widgets import CardFrame, MetricCard, StatusBadge

if TYPE_CHECKING:
    from ..app import NcmpGuiApp


class DashboardPage(ttk.Frame):
    """Main console page with 5 metric cards, controls, progress bar, last run result, and filterable log."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._log_buffer: deque[tuple[str, str]] = deque(maxlen=1500)
        self._cards: list[CardFrame] = []
        self._badges: list[StatusBadge] = []

        # Row 1: 5 Summary Cards (strict "暂无数据" when unknown)
        cards_row = ttk.Frame(self, style="App.TFrame")
        cards_row.pack(fill="x", pady=(0, 12))
        for col in range(5):
            cards_row.columnconfigure(col, weight=1, uniform="dash_metric")

        app.card_account_var = tk.StringVar(value="暂无数据")
        app.card_account_sub_var = tk.StringVar(value="未配置凭证")
        app.card_base_var = tk.StringVar(value="待检查")
        app.card_local_var = tk.StringVar(value="0 / 0")
        app.card_local_sub_var = tk.StringVar(value="本地提交 0 / 0")
        app.card_weekly_var = tk.StringVar(value="暂无数据")
        app.card_weekly_sub_var = tk.StringVar(value="当周接口快照")
        app.card_period_var = tk.StringVar(value="暂无数据")
        app.card_period_sub_var = tk.StringVar(value="官方本期累计")
        app.card_next_run_var = tk.StringVar(value="暂无数据")
        app.card_next_run_sub_var = tk.StringVar(value="定时任务未开启")
        app.card_state_var = tk.StringVar(value="空闲")

        c1 = MetricCard(cards_row, p, "当前账号", app.card_account_var, sub_var=app.card_account_sub_var)
        c2 = MetricCard(cards_row, p, "今日任务状态", app.card_base_var, sub_var=app.card_local_sub_var)
        c3 = MetricCard(cards_row, p, "本周积分", app.card_weekly_var, sub_var=app.card_weekly_sub_var, accent=True)
        c4 = MetricCard(cards_row, p, "本期积分", app.card_period_var, sub_var=app.card_period_sub_var, accent=True)
        c5 = MetricCard(cards_row, p, "下次计划运行", app.card_next_run_var, sub_var=app.card_next_run_sub_var)

        for idx, card in enumerate((c1, c2, c3, c4, c5)):
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))
            self._cards.append(card)

        # Optional one-click recovery banner (hidden when healthy)
        self._recovery_card = CardFrame(self, p, padding=(12, 8))
        self._cards.append(self._recovery_card)
        self._recovery_badge_var = tk.StringVar(value="注意")
        self._recovery_badge = StatusBadge(self._recovery_card.inner, p, textvariable=self._recovery_badge_var, tone="danger")
        self._recovery_badge.pack(side="left", padx=(0, 8))
        self._badges.append(self._recovery_badge)
        self._recovery_text_var = tk.StringVar(value="")
        ttk.Label(self._recovery_card.inner, textvariable=self._recovery_text_var, style="CardSub.TLabel", wraplength=600).pack(
            side="left", fill="x", expand=True
        )
        self._recovery_btns_frame = ttk.Frame(self._recovery_card.inner, style="Card.TFrame")
        self._recovery_btns_frame.pack(side="right")

        # Row 2: Task Controls & Progress Card
        ctrl_card = CardFrame(self, p, padding=(14, 12))
        self._ctrl_card = ctrl_card
        ctrl_card.pack(fill="x", pady=(0, 12))
        self._cards.append(ctrl_card)

        btn_row = ttk.Frame(ctrl_card.inner, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(0, 8))

        app.start_btn = ttk.Button(
            btn_row,
            text="开始自动评分",
            command=app._start_run_async,
            style="Accent.TButton",
        )
        app.start_btn.pack(side="left", padx=(0, 8))

        app.stop_btn = ttk.Button(
            btn_row,
            text="停止任务",
            command=app._stop_run,
            state="disabled",
        )
        app.stop_btn.pack(side="left", padx=(0, 8))

        app.preview_btn = ttk.Button(
            btn_row,
            text="只读预览",
            command=app._start_readonly_preview_async,
        )
        app.preview_btn.pack(side="left", padx=(0, 8))

        app.dash_status_btn = ttk.Button(
            btn_row,
            text="检查状态",
            command=app._check_status_async,
        )
        app.dash_status_btn.pack(side="left", padx=(0, 8))

        app.sim_btn = ttk.Button(
            btn_row,
            text="离线模拟",
            command=app._start_offline_sim_async,
        )
        app.sim_btn.pack(side="left")

        app.dash_state_badge = StatusBadge(
            btn_row,
            p,
            textvariable=app.card_state_var,
            tone="neutral",
            padx=10,
            pady=4,
            font_size=9,
        )
        app.dash_state_badge.pack(side="right")
        self._badges.append(app.dash_state_badge)

        toggles_row = ttk.Frame(ctrl_card.inner, style="Card.TFrame")
        toggles_row.pack(fill="x", pady=(0, 10))

        app.quick_dry_run = tk.BooleanVar(value=app.cfg.strategy.dry_run)
        app.quick_extra = tk.BooleanVar(value=app.cfg.strategy.enable_extra)
        app.quick_refresh = tk.BooleanVar(value=app.cfg.auth.auto_refresh)
        app.quick_auto_close = tk.BooleanVar(value=app.auto_close_default)
        app.quick_all_accounts = tk.BooleanVar(value=app._all_accounts_default)

        for label, var in (
            ("演练模式", app.quick_dry_run),
            ("额外评定", app.quick_extra),
            ("自动续期", app.quick_refresh),
            ("多账号顺序", app.quick_all_accounts),
            ("完成后自动关闭", app.quick_auto_close),
        ):
            ttk.Checkbutton(
                toggles_row,
                text=label,
                variable=var,
                style="Card.TCheckbutton",
            ).pack(side="left", padx=(0, 14))

        prog_row = ttk.Frame(ctrl_card.inner, style="Card.TFrame")
        prog_row.pack(fill="x")
        app.progress_var = tk.StringVar(value="就绪")
        app.progress_pct_var = tk.StringVar(value="0%")
        ttk.Label(prog_row, textvariable=app.progress_var, style="CardSub.TLabel").pack(side="left", fill="x", expand=True)
        ttk.Label(prog_row, textvariable=app.progress_pct_var, style="CardMuted.TLabel").pack(side="right", padx=(8, 0))
        app.progress_bar = ttk.Progressbar(
            prog_row,
            mode="determinate",
            maximum=100,
            value=0,
            length=260,
            style="Accent.Horizontal.TProgressbar",
        )
        app.progress_bar.pack(side="right")

        # Row 3: Recent Run Result Card
        last_card = CardFrame(self, p, padding=(14, 10))
        last_card.pack(fill="x", pady=(0, 12))
        self._cards.append(last_card)

        last_top = ttk.Frame(last_card.inner, style="Card.TFrame")
        last_top.pack(fill="x")
        ttk.Label(last_top, text="最近一次运行结果", style="CardTitle.TLabel").pack(side="left", padx=(0, 10))
        app.last_run_badge_var = tk.StringVar(value="暂无数据")
        app.last_run_badge = StatusBadge(last_top, p, textvariable=app.last_run_badge_var, tone="neutral")
        app.last_run_badge.pack(side="left")
        self._badges.append(app.last_run_badge)

        app.last_run_time_var = tk.StringVar(value="暂无数据")
        ttk.Label(last_top, textvariable=app.last_run_time_var, style="CardMuted.TLabel").pack(side="right")

        app.last_run_summary_var = tk.StringVar(value="尚无本次会话运行记录，可点击“只读预览”或“离线模拟”安全体验。")
        ttk.Label(last_card.inner, textvariable=app.last_run_summary_var, style="CardSub.TLabel", wraplength=860).pack(
            anchor="w",
            pady=(6, 0),
        )

        # Row 4: Real-time Log Card with Level Colors & Filtering
        log_card = CardFrame(self, p, padding=(12, 10))
        log_card.pack(fill="both", expand=True)
        self._cards.append(log_card)

        log_hdr = ttk.Frame(log_card.inner, style="Card.TFrame")
        log_hdr.pack(fill="x", pady=(0, 8))
        ttk.Label(log_hdr, text="实时运行日志 (UTC+8)", style="CardTitle.TLabel").pack(side="left")

        app.clear_log_btn = ttk.Button(log_hdr, text="清空日志", style="Compact.TButton", command=self.clear_logs)
        app.clear_log_btn.pack(side="right", padx=(6, 0))
        ttk.Button(log_hdr, text="复制日志", style="Compact.TButton", command=self._copy_logs).pack(side="right", padx=(6, 0))

        ttk.Label(log_hdr, text="关键词:", style="CardSub.TLabel").pack(side="right", padx=(8, 4))
        app.log_search_var = tk.StringVar(value="")
        log_search_entry = ttk.Entry(log_hdr, textvariable=app.log_search_var, width=14)
        log_search_entry.pack(side="right", padx=(0, 8))
        log_search_entry.bind("<KeyRelease>", lambda _e: self._rerender_logs())

        ttk.Label(log_hdr, text="级别:", style="CardSub.TLabel").pack(side="right", padx=(0, 4))
        app.log_level_filter_var = tk.StringVar(value="全部")
        level_combo = ttk.Combobox(
            log_hdr,
            textvariable=app.log_level_filter_var,
            values=("全部", "INFO", "WARNING", "ERROR", "DEBUG"),
            state="readonly",
            width=9,
        )
        level_combo.pack(side="right")
        level_combo.bind("<<ComboboxSelected>>", lambda _e: self._rerender_logs())

        log_wrap = tk.Frame(log_card.inner, bg=p.border, bd=0)
        log_wrap.pack(fill="both", expand=True)
        self._log_wrap = log_wrap

        app.log_text = ScrolledText(
            log_wrap,
            wrap="word",
            state="disabled",
            font=(MONO_FAMILY, 9),
            bg=p.bg_input,
            fg=p.text_primary,
            insertbackground=p.text_primary,
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        app.log_text.pack(fill="both", expand=True, padx=1, pady=1)
        self._configure_log_tags(p)

    def _configure_log_tags(self, palette: ThemePalette) -> None:
        self.app.log_text.configure(
            bg=palette.bg_input,
            fg=palette.text_primary,
            insertbackground=palette.text_primary,
        )
        self.app.log_text.tag_configure("INFO", foreground=palette.log_info)
        self.app.log_text.tag_configure("WARNING", foreground=palette.log_warning)
        self.app.log_text.tag_configure("ERROR", foreground=palette.log_error)
        self.app.log_text.tag_configure("CRITICAL", foreground=palette.log_error)
        self.app.log_text.tag_configure("DEBUG", foreground=palette.log_debug)

    def _matches_filter(self, level: str, text: str) -> bool:
        lvl_filter = self.app.log_level_filter_var.get()
        if lvl_filter and lvl_filter != "全部":
            if lvl_filter == "ERROR":
                if level not in {"ERROR", "CRITICAL"}:
                    return False
            elif level != lvl_filter:
                return False
        kw = self.app.log_search_var.get().strip().lower()
        if kw and kw not in text.lower():
            return False
        return True

    def append_log_batch(self, batch: list[tuple[str, str]]) -> None:
        if not batch:
            return
        for item in batch:
            self._log_buffer.append(item)
        filtered = [(lvl, txt) for lvl, txt in batch if self._matches_filter(lvl, txt)]
        if not filtered:
            return
        log_widget = self.app.log_text
        try:
            at_bottom = log_widget.yview()[1] >= 0.98
        except tk.TclError:
            at_bottom = True
        log_widget.config(state="normal")
        for level, text in filtered:
            log_widget.insert("end", text + "\n", level)
        # Keep display line count bounded cleanly
        try:
            line_count = int(log_widget.index("end-1c").split(".")[0])
            if line_count > 1600:
                trim = line_count - 1250
                log_widget.delete("1.0", f"{trim + 1}.0")
        except (tk.TclError, ValueError):
            pass
        if at_bottom:
            log_widget.see("end")
        log_widget.config(state="disabled")

    def _rerender_logs(self) -> None:
        log_widget = self.app.log_text
        log_widget.config(state="normal")
        log_widget.delete("1.0", "end")
        for level, text in self._log_buffer:
            if self._matches_filter(level, text):
                log_widget.insert("end", text + "\n", level)
        log_widget.see("end")
        log_widget.config(state="disabled")

    def clear_logs(self) -> None:
        self._log_buffer.clear()
        self.app._log_line_count = 0
        self.app.log_text.config(state="normal")
        self.app.log_text.delete("1.0", "end")
        self.app.log_text.config(state="disabled")

    def _copy_logs(self) -> None:
        content = self.app.log_text.get("1.0", "end").strip()
        if not content:
            self.app.show_toast("当前没有可复制的日志", tone="warning")
            return
        safe_copy(self, content, show_popup=False)
        self.app.show_toast("日志已复制到剪贴板", tone="success")

    def set_last_run_result(self, label: str, tone: str, message: str, timestamp: str) -> None:
        self.app.last_run_badge_var.set(label)
        self.app.last_run_badge.set_tone(tone, self.app.palette)
        self.app.last_run_time_var.set(timestamp)
        self.app.last_run_summary_var.set(message)

    def set_state_badge_tone(self, tone: str) -> None:
        self.app.dash_state_badge.set_tone(tone, self.app.palette)

    def set_recovery_banner(
        self,
        visible: bool,
        *,
        badge: str = "需要处理",
        detail: str = "",
        tone: str = "danger",
        actions: Sequence[tuple[str, Callable[[], None]]] = (),
    ) -> None:
        """Show or hide the dashboard one-click recovery strip directly above controls."""
        for child in self._recovery_btns_frame.winfo_children():
            child.destroy()
        if not visible:
            self._recovery_card.pack_forget()
            return
        self._recovery_badge_var.set(badge)
        self._recovery_badge.set_tone(tone, self.app.palette)
        self._recovery_text_var.set(detail)
        for label, cb in actions:
            ttk.Button(self._recovery_btns_frame, text=label, style="Compact.TButton", command=cb).pack(
                side="left", padx=(6, 0)
            )
        if not self._recovery_card.winfo_manager():
            self._recovery_card.pack(fill="x", pady=(0, 10), before=self._ctrl_card)

    def get_buffered_logs(self) -> list[tuple[str, str]]:
        return list(self._log_buffer)

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        for badge in self._badges:
            badge.apply_theme(palette)
        self._log_wrap.configure(bg=palette.border)
        self._configure_log_tags(palette)
