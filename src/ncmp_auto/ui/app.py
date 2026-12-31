"""Main modern desktop application shell (`NcmpGuiApp`) for `ncmp-auto`."""

from __future__ import annotations

import json
import logging
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from .. import __version__
from ..api import (
    AccountInfo,
    ApiRequestError,
    AuthExpiredError,
    NeteasePartnerClient,
    OfflineMockPartnerClient,
    RiskControlError,
    fetch_status_snapshot,
    sanitize_inspect_payload,
)
from ..config import (
    PRESET_BY_KEY,
    AppConfig,
    CookieAccount,
    apply_validated_updates,
    get_active_account,
    load_config,
    mask_secret,
    resolve_account_scope,
    resolve_effective_target_score,
    save_app_config,
    switch_cookie_account,
    upsert_cookie_account,
)
from ..cookie_extractor import extract_cookies_from_text
from ..logger import ensure_utf8_stdio, setup_logging
from ..runner import (
    EXIT_AUTH_EXPIRED,
    EXIT_LOCKED,
    EXIT_NEEDS_VERIFY,
    EXIT_RISK_CONTROL,
    OUTCOME_CANCELLED,
    OUTCOME_FAILED,
    OUTCOME_NEEDS_VERIFY,
    OUTCOME_PARTIAL_SUCCESS,
    OUTCOME_PROTECTED_STOP,
    OUTCOME_SKIPPED,
    OUTCOME_SUCCESS,
    BatchRunSummary,
    RunSummary,
    RunnerProgress,
    TaskRunner,
    run_all_accounts,
)
from ..storage import (
    ProgressStore,
    StateCorruptedError,
    StatePermissionError,
    StateSchemaError,
    StorageError,
    get_week_id,
    now_cst,
)
from ..strategy import RatingStrategy
from .controller import AppController
from .dialogs import CookieLoginDialog, CookieManagerDialog, OnboardingWizardDialog, QrLoginDialog
from .lifecycle import QueueLogHandler, TimerRegistry, UiDispatcher, safe_copy
from .pages import (
    AccountsPage,
    CalendarPage,
    DashboardPage,
    DiagnosticsPage,
    HistoryPage,
    SchedulePage,
    SettingsPage,
    StatsPage,
)
from .prefs import (
    DEFAULT_HEIGHT,
    DEFAULT_MIN_HEIGHT,
    DEFAULT_MIN_WIDTH,
    DEFAULT_WIDTH,
    clamp_window_geometry,
    load_ui_prefs,
    save_ui_prefs,
)
from .theme import ThemeManager, ThemePalette, enable_windows_dpi_awareness
from .widgets import NavItem, SidebarNav, StatusBadge, ToastManager

logger = logging.getLogger("ncmp_auto.gui")

NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("dashboard", "首页控制台", "⌂"),
    NavItem("accounts", "账号管理", "◉"),
    NavItem("calendar", "评定日历", "▦"),
    NavItem("stats", "数据统计", "◫"),
    NavItem("history", "历史记录", "≡"),
    NavItem("schedule", "定时任务", "◷"),
    NavItem("diagnostics", "诊断中心", "◎"),
    NavItem("settings", "系统设置", "⚙"),
)

PAGE_META: dict[str, tuple[str, str]] = {
    "dashboard": ("首页控制台", "运行总览、实时进度、最近结果与分级日志"),
    "accounts": ("账号管理", "多账号 Cookie 脱敏管理、批量检测与快捷导入"),
    "calendar": ("评定日历", "四周按期计划、语义色状态、悬停明细与三维度输出"),
    "stats": ("数据统计", "每日趋势柱图、历史积分快照折线与 Markdown 周报"),
    "history": ("历史记录", "日期/账号/模式筛选、实时搜索、分页浏览与 CSV 导出"),
    "schedule": ("定时任务", "Windows 开机自启动与每日计划任务管理"),
    "diagnostics": ("诊断中心", "本地存储健康检查、备份恢复与脱敏接口排障"),
    "settings": ("系统设置", "外观主题、窗口记忆、评分策略与风控参数"),
}


def _gui_attr(name: str, fallback):
    """Resolve hookable symbols through `ncmp_auto.gui` so tests patching that module keep working."""
    mod = sys.modules.get("ncmp_auto.gui")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


class _PageRouterNotebookProxy:
    """Lightweight compatibility shim mimicking `ttk.Notebook.tabs()` / `select()` over Sidebar pages."""

    def __init__(self, app: NcmpGuiApp) -> None:
        self._app = app

    def tabs(self) -> tuple[str, ...]:
        return tuple(str(self._app._pages[item.key]) for item in NAV_ITEMS)

    def select(self, tab_id: object | None = None) -> str:
        if tab_id is None:
            return str(self._app._pages[self._app._active_page_key])
        target_str = str(tab_id)
        for key, widget in self._app._pages.items():
            if target_str == key or target_str == str(widget):
                self._app.show_page(key)
                return str(widget)
        return str(self._app._pages[self._app._active_page_key])


class NcmpGuiApp:
    """Modern sidebar-driven desktop GUI for NetEase Music Partner automation."""

    def __init__(
        self,
        root: tk.Tk,
        config_path: str | Path | None = None,
        debug: bool = False,
        *,
        auto_run: bool = False,
        auto_close: bool = False,
        startup_delay_sec: int = 0,
        all_accounts: bool = False,
    ) -> None:
        self.root = root
        self.debug = debug
        self.auto_run = bool(auto_run)
        self.auto_close_default = bool(auto_close)
        self.startup_delay_sec = max(0, int(startup_delay_sec))
        self._all_accounts_default = bool(all_accounts)

        self.cfg = load_config(config_path)
        self.store = ProgressStore(self.cfg.storage.data_dir)
        self.prefs = load_ui_prefs(self.cfg.storage.data_dir)
        self._state_blocked = False
        self._active_recovery_kind = ""
        self._ensure_initial_account_in_memory()

        self._header_account_id_map: dict[str, str] = {}
        self._stats_account_uid_map: dict[str, str] = {}
        self._destroyed = False
        self._running = False
        self._loading_form = False
        self._settings_dirty = False
        self._ready_for_geom = False
        self._stop_event: threading.Event | None = None
        self._dispatcher = UiDispatcher()
        self._timers = TimerRegistry(root)
        self._log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._log_line_count = 0
        self._client_cache: tuple[tuple[str, str], NeteasePartnerClient] | None = None

        # Legacy timer-id tracking mirrors (kept for inspection by tests & safe cancellation)
        self._after_id: str | None = None
        self._sched_after_id: str | None = None
        self._autorun_after_id: str | None = None
        self._autoclose_after_id: str | None = None
        self._settings_scroll_after_id: str | None = None
        self._stats_search_after_id: str | None = None
        self._settings_canvas_width = 0
        self._stats_render_sig: tuple[object, ...] | None = None
        self._autorun_pending = False
        self._last_markdown = ""
        self._last_inspect_json = ""
        self._show_music_u = False
        self._show_csrf = False
        self._calendar_period_offset = 0
        self._selected_calendar_date = now_cst().strftime("%Y-%m-%d")
        self._cal_cells: dict[tuple[int, int], dict[str, object]] = {}
        self._cal_canvas_size: tuple[int, int] = (0, 0)
        self._cal_col_headers: list[int] = []
        self._cal_row_headers: list[int] = []
        self._cal_cell_bounds: dict[tuple[int, int], tuple[float, float, float, float]] = {}
        self._active_page_key = "dashboard"
        self._active_tab = ""
        self._pages: dict[str, ttk.Frame] = {}
        self._mousewheel_bound = False

        # Background task controller & theme manager
        self.controller = AppController(self)
        self.theme_manager = ThemeManager(root, initial_mode=self.prefs.theme)
        self.palette: ThemePalette = self.theme_manager.palette

        self._setup_logging()
        self._ensure_state_healthy_on_start()
        self._configure_window()
        self._build_shell()
        self._load_config_into_form()
        self._bind_dirty_traces()
        self._refresh_header_account_switcher()
        self._refresh_dashboard_cards()
        self._refresh_stats_view(force=True)
        self._bind_settings_mousewheel()
        self._poll_log_queue()
        if self._state_blocked:
            self._show_recovery_for("state_blocked", "本地状态文件 state.json 处于异常锁定状态，请前往诊断中心恢复备份或重置。")

        # Defer schedule query & geometry persistence until initial layout settles
        self._sched_after_id = self._timers.schedule(
            "sched_init",
            220,
            lambda: self.schedule_page.refresh_schedule_async(silent=True) if not self._destroyed else None,
        )
        self._timers.schedule("geom_ready", 400, self._mark_geom_ready)
        if not self.auto_run and not self._state_blocked and not self.cfg.auth.music_u and not self.prefs.skip_onboarding:
            self._timers.schedule("onboarding_init", 260, self._maybe_show_onboarding_on_start)
        if self.auto_run:
            self._autorun_after_id = self._timers.schedule(
                "autorun",
                300,
                lambda: self._begin_auto_run(self.startup_delay_sec) if not self._destroyed else None,
            )

        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.protocol("WM_DELETE_WINDOW", lambda: self._on_close(prompt_unsaved=True))

    def _setup_logging(self) -> None:
        root_logger = setup_logging(self.cfg.logging, debug=self.debug)
        for handler in list(root_logger.handlers):
            if isinstance(handler, QueueLogHandler):
                root_logger.removeHandler(handler)
        self._queue_handler = QueueLogHandler(self._log_queue)
        root_logger.addHandler(self._queue_handler)

    def _ensure_state_healthy_on_start(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        try:
            self.store.load_state()
            return
        except (StateCorruptedError, StateSchemaError) as exc:
            logger.error("启动检测到状态文件异常: %s", exc)
            if exc.backup_available:
                recover = mb.askyesno(
                    "状态文件已损坏",
                    f"{exc}\n\n检测到有效的备份文件 state.json.bak。\n"
                    "点击「是」将归档损坏文件并从备份恢复；\n"
                    "点击「否」将保留原损坏文件且不自动覆盖。",
                    parent=self.root,
                )
                if recover:
                    archived = self.store.recover_state_from_backup()
                    logger.warning("已从备份恢复 state.json，原损坏文件已归档为: %s", archived)
                    return
                self._state_blocked = True
                return
            reset = mb.askyesno(
                "状态文件已损坏",
                f"{exc}\n\n未检测到可用备份文件。\n"
                "点击「是」将归档损坏文件并重置为空状态（历史 JSONL 保留）；\n"
                "点击「否」将保留原损坏文件且不自动覆盖。",
                parent=self.root,
            )
            if reset:
                archived = self.store.reset_corrupted_state()
                logger.warning("已归档损坏 state.json 并重置为空状态: %s", archived)
                return
            self._state_blocked = True
        except StatePermissionError as exc:
            self._state_blocked = True
            logger.error("状态文件权限错误: %s", exc)
            mb.showerror("状态文件无法访问", str(exc), parent=self.root)
        except StorageError as exc:
            self._state_blocked = True
            logger.error("状态文件异常: %s", exc)
            mb.showerror("状态文件异常", str(exc), parent=self.root)

    def _configure_window(self) -> None:
        self.root.title(f"ncmp-auto · 网易云音乐合伙人助手 v{__version__}")
        self.root.minsize(DEFAULT_MIN_WIDTH, DEFAULT_MIN_HEIGHT)
        self.root.configure(bg=self.palette.bg_app)

    def _build_shell(self) -> None:
        p = self.palette

        # Root two-column frame: Sidebar | Right Area
        self._shell_frame = tk.Frame(self.root, bg=p.bg_app, bd=0)
        self._shell_frame.pack(fill="both", expand=True)

        # Left Navigation Rail
        self.sidebar = SidebarNav(
            self._shell_frame,
            p,
            NAV_ITEMS,
            on_select=self.show_page,
            width=204,
        )
        self.sidebar.pack(side="left", fill="y")

        # Sidebar footer widgets
        self._sb_state_lbl = tk.Label(
            self.sidebar.footer,
            text="运行状态",
            bg=p.bg_sidebar,
            fg=p.text_muted,
            font=("Microsoft YaHei UI", 8),
            anchor="w",
        )
        self._sb_state_lbl.pack(fill="x", pady=(0, 4))
        self._sb_state_badge = StatusBadge(
            self.sidebar.footer,
            p,
            textvariable=None,
            text="空闲",
            tone="neutral",
            padx=8,
            pady=3,
        )
        self._sb_state_badge.pack(fill="x", pady=(0, 8))

        self.cookie_mgr_btn = ttk.Button(
            self.sidebar.footer,
            text="管理多账号 Cookie",
            style="Compact.TButton",
            command=self._open_cookie_manager,
        )
        self.cookie_mgr_btn.pack(fill="x", pady=(0, 6))

        self._sb_version_lbl = ttk.Label(
            self.sidebar.footer,
            text=f"版本 v{__version__} · Tkinter",
            style="SidebarMuted.TLabel",
        )
        self._sb_version_lbl.pack(anchor="w")

        # Vertical hairline divider
        self._sidebar_divider = tk.Frame(self._shell_frame, bg=p.border, width=1)
        self._sidebar_divider.pack(side="left", fill="y")

        # Right area: Top status bar + optional error banner + stacked content pages
        self._right_area = tk.Frame(self._shell_frame, bg=p.bg_app, bd=0)
        self._right_area.pack(side="left", fill="both", expand=True)

        # Top Status Bar
        self._topbar = ttk.Frame(self._right_area, style="Topbar.TFrame", padding=(18, 10))
        self._topbar.pack(fill="x")
        self._topbar_border = tk.Frame(self._right_area, bg=p.border, height=1)
        self._topbar_border.pack(fill="x")

        title_box = ttk.Frame(self._topbar, style="Topbar.TFrame")
        title_box.pack(side="left", fill="y")
        self.page_title_var = tk.StringVar(value=PAGE_META["dashboard"][0])
        self.page_subtitle_var = tk.StringVar(value=PAGE_META["dashboard"][1])
        self.account_var = tk.StringVar(value=self._format_account_badge(None))
        ttk.Label(title_box, textvariable=self.page_title_var, style="PageTitle.TLabel").pack(anchor="w")
        ttk.Label(title_box, textvariable=self.account_var, style="TopSub.TLabel").pack(anchor="w", pady=(1, 0))

        top_right = ttk.Frame(self._topbar, style="Topbar.TFrame")
        top_right.pack(side="right", fill="y")

        acc_row = ttk.Frame(top_right, style="Topbar.TFrame")
        acc_row.pack(anchor="e", pady=(0, 4))
        self.header_status_badge_var = tk.StringVar(value="待检查")
        self.header_status_badge = StatusBadge(acc_row, p, textvariable=self.header_status_badge_var, tone="neutral")
        self.header_status_badge.pack(side="left", padx=(0, 8))
        ttk.Label(acc_row, text="账号:", style="TopSub.TLabel").pack(side="left", padx=(0, 4))
        self.header_account_var = tk.StringVar(value="")
        self.header_account_combo = ttk.Combobox(
            acc_row,
            textvariable=self.header_account_var,
            state="readonly",
            width=18,
        )
        self.header_account_combo.pack(side="left", padx=(0, 8))
        self.header_account_combo.bind("<<ComboboxSelected>>", self._on_header_account_selected)

        self.theme_toggle_btn = ttk.Button(
            acc_row,
            text="☀ 浅色" if p.is_dark else "☾ 深色",
            style="Ghost.TButton",
            command=self.toggle_theme,
        )
        self.theme_toggle_btn.pack(side="left")

        btn_row = ttk.Frame(top_right, style="Topbar.TFrame")
        btn_row.pack(anchor="e")
        self.qr_btn = ttk.Button(
            btn_row,
            text="一键提取 Cookie",
            command=self._open_cookie_login,
            style="Accent.TButton",
        )
        self.qr_btn.pack(side="left", padx=(0, 6))
        self.status_btn = ttk.Button(
            btn_row,
            text="检查状态",
            style="Compact.TButton",
            command=self._check_status_async,
        )
        self.status_btn.pack(side="left", padx=(0, 6))
        self.refresh_btn = ttk.Button(
            btn_row,
            text="刷新 Cookie",
            style="Compact.TButton",
            command=self._refresh_cookie_async,
        )
        self.refresh_btn.pack(side="left")

        # Corrupted-state warning banner (shown only when self._state_blocked is True)
        self._state_banner = tk.Frame(self._right_area, bg=p.danger_bg, padx=16, pady=8)
        self._state_banner_lbl = tk.Label(
            self._state_banner,
            text="⚠ 检测到 state.json 异常且尚未恢复，任务执行与写入已被安全阻止。",
            bg=p.danger_bg,
            fg=p.danger_fg,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self._state_banner_lbl.pack(side="left")
        ttk.Button(
            self._state_banner,
            text="前往诊断中心恢复",
            style="Compact.TButton",
            command=lambda: self.show_page("diagnostics"),
        ).pack(side="right")

        # Content stack container
        self._content_stack = ttk.Frame(self._right_area, style="App.TFrame")
        self._content_stack.pack(fill="both", expand=True)
        self._content_stack.rowconfigure(0, weight=1)
        self._content_stack.columnconfigure(0, weight=1)

        # Build all 8 modular pages
        self.dashboard_page = DashboardPage(self._content_stack, self)
        self.accounts_page = AccountsPage(self._content_stack, self)
        self.calendar_page = CalendarPage(self._content_stack, self)
        self.stats_page = StatsPage(self._content_stack, self)
        self.history_page = HistoryPage(self._content_stack, self)
        self.schedule_page = SchedulePage(self._content_stack, self)
        self.diagnostics_page = DiagnosticsPage(self._content_stack, self)
        self.settings_page = SettingsPage(self._content_stack, self)

        self._pages = {
            "dashboard": self.dashboard_page,
            "accounts": self.accounts_page,
            "calendar": self.calendar_page,
            "stats": self.stats_page,
            "history": self.history_page,
            "schedule": self.schedule_page,
            "diagnostics": self.diagnostics_page,
            "settings": self.settings_page,
        }
        for page in self._pages.values():
            page.grid(row=0, column=0, sticky="nsew")

        # Backward-compatible attribute aliases
        self.tab_dashboard = self.dashboard_page
        self.tab_accounts = self.accounts_page
        self.tab_calendar = self.calendar_page
        self.tab_stats = self.stats_page
        self.tab_history = self.history_page
        self.tab_schedule = self.schedule_page
        self.tab_diagnostics = self.diagnostics_page
        self.tab_inspect = self.diagnostics_page
        self.tab_settings = self.settings_page
        self.notebook = _PageRouterNotebookProxy(self)

        # Non-blocking toast banner
        self.toast = ToastManager(self._right_area, self._timers, p)

        # Mirror sidebar state badge with card_state_var updates
        self.card_state_var.trace_add("write", lambda *_: self._sync_state_badges())

        if self._state_blocked:
            self._set_state_banner(visible=True)

        self.show_page("dashboard", initial=True)

    def _set_state_banner(self, *, visible: bool) -> None:
        if visible:
            self._state_banner.pack(fill="x", before=self._content_stack)
        else:
            self._state_banner.pack_forget()

    def _sync_state_badges(self) -> None:
        if self._destroyed:
            return
        text = self.card_state_var.get()
        if any(k in text for k in ("失效", "风控", "失败", "待核对", "异常")):
            tone = "danger"
        elif any(k in text for k in ("保护性", "部分", "已有任务", "停止", "取消")):
            tone = "warning"
        elif any(k in text for k in ("中...", "等待")):
            tone = "info"
        elif any(k in text for k in ("已完成", "演练完成", "跳过")):
            tone = "success"
        else:
            tone = "neutral"
        self.dashboard_page.set_state_badge_tone(tone)
        self._sb_state_badge.set_tone(tone, self.palette, text=text)

    # --- Navigation & Theme ---

    def show_page(self, key: str, *, initial: bool = False) -> None:
        if key not in self._pages:
            return
        prev_key = self._active_page_key
        if not initial and prev_key == "settings" and key != "settings" and self._settings_dirty:
            self.show_toast("系统设置有未保存修改，记得点击「保存配置」", tone="warning")

        if prev_key == "calendar" and key != "calendar":
            self.calendar_page.hide_tooltip()
        elif prev_key == "stats" and key != "stats":
            self.stats_page.hide_tooltips()

        self._active_page_key = key
        self._active_tab = str(self._pages[key])
        self.sidebar.set_active(key)
        self._pages[key].tkraise()
        title, _sub = PAGE_META[key]
        self.page_title_var.set(title)

        if key == "calendar" and not initial:
            self.calendar_page.refresh_view()
        elif key == "accounts" and not initial:
            self.accounts_page.refresh_table()
        elif key == "diagnostics" and not initial:
            self.diagnostics_page.refresh_health()
        elif key == "history" and not initial:
            self.history_page.refresh_from_store()
        elif key == "stats" and not initial:
            self._refresh_stats_view(force=True)

        if not initial:
            self.prefs.last_page = key

    def set_theme_mode(self, mode: str) -> None:
        palette = self.theme_manager.set_mode(mode)
        self.palette = palette
        if hasattr(self, "var_theme_mode"):
            self.var_theme_mode.set(palette.name)
        self.prefs.theme = palette.name
        self._save_prefs()
        self._apply_theme_to_shell(palette)
        self.show_toast("已切换为深色模式" if palette.is_dark else "已切换为浅色模式", tone="info", duration_ms=2000)

    def toggle_theme(self) -> None:
        next_mode = "light" if self.palette.is_dark else "dark"
        self.set_theme_mode(next_mode)

    def _apply_theme_to_shell(self, p: ThemePalette) -> None:
        self._shell_frame.configure(bg=p.bg_app)
        self._right_area.configure(bg=p.bg_app)
        self._sidebar_divider.configure(bg=p.border)
        self._topbar_border.configure(bg=p.border)
        self._sb_state_lbl.configure(bg=p.bg_sidebar, fg=p.text_muted)
        self._sb_state_badge.apply_theme(p)
        self._state_banner.configure(bg=p.danger_bg)
        self._state_banner_lbl.configure(bg=p.danger_bg, fg=p.danger_fg)
        self.header_status_badge.apply_theme(p)
        self.theme_toggle_btn.configure(text="☀ 浅色" if p.is_dark else "☾ 深色")
        self.sidebar.apply_theme(p)
        self.toast.apply_theme(p)
        for page in self._pages.values():
            if hasattr(page, "apply_theme"):
                page.apply_theme(p)  # type: ignore[attr-defined]
        self._sync_state_badges()

    def show_toast(self, message: str, *, tone: str = "info", duration_ms: int = 3200) -> None:
        if not self._destroyed and hasattr(self, "toast"):
            self.toast.show(message, tone=tone, duration_ms=duration_ms)

    # --- Window Geometry Persistence ---

    def _mark_geom_ready(self) -> None:
        self._ready_for_geom = True

    def _save_prefs(self) -> None:
        save_ui_prefs(self.cfg.storage.data_dir, self.prefs)

    def _capture_window_geometry(self) -> None:
        if self._destroyed or not self.prefs.remember_geometry:
            return
        try:
            if self.root.state() != "normal":
                return
            w = self.root.winfo_width()
            h = self.root.winfo_height()
            x = self.root.winfo_x()
            y = self.root.winfo_y()
        except tk.TclError:
            return
        if w < 640 or h < 420:
            return
        self.prefs.window_width = int(w)
        self.prefs.window_height = int(h)
        self.prefs.window_x = int(x)
        self.prefs.window_y = int(y)

    def _on_root_configure(self, event: tk.Event) -> None:
        if self._destroyed or not self._ready_for_geom or event.widget is not self.root:
            return
        if not self.prefs.remember_geometry:
            return
        self._timers.schedule("geom_save", 400, self._flush_window_geometry)

    def _flush_window_geometry(self) -> None:
        if self._destroyed or not self.prefs.remember_geometry:
            return
        self._capture_window_geometry()
        self._save_prefs()

    def _on_remember_geometry_toggled(self) -> None:
        self.prefs.remember_geometry = bool(self.var_remember_geometry.get())
        if self.prefs.remember_geometry:
            self._capture_window_geometry()
        self._save_prefs()
        self.show_toast("已更新窗口位置记忆偏好", tone="info", duration_ms=2000)

    def reset_window_geometry(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w, h, x, y = clamp_window_geometry(DEFAULT_WIDTH, DEFAULT_HEIGHT, None, None, sw, sh)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.prefs.window_width = w
        self.prefs.window_height = h
        self.prefs.window_x = x
        self.prefs.window_y = y
        self._save_prefs()
        self.show_toast(f"已重置窗口尺寸为 {w}×{h}", tone="success")

    # --- Dirty Config Tracking ---

    def _bind_dirty_traces(self) -> None:
        tracked_vars = (
            self.var_music_u,
            self.var_csrf,
            self.var_raw_cookie,
            self.var_auto_refresh,
            self.var_enable_extra,
            self.var_sync_circle,
            self.var_base_limit,
            self.var_extra_limit,
            self.var_score_min,
            self.var_score_max,
            self.var_score_weights,
            self.var_comment,
            self.var_delay_min,
            self.var_delay_max,
            self.var_first_delay,
            self.var_shuffle_works,
            self.var_long_pause_prob,
            self.var_max_streak,
            self.var_cooldown_hours,
            self.var_random_skip_enabled,
            self.var_random_skip_prob,
            self.var_max_skip_week,
            self.var_target_period_score,
            self.var_enable_multi_dim,
            self.var_multi_dim_prob,
            self.var_multi_dim_names,
            self.var_notify_enabled,
            self.var_notify_channel,
            self.var_notify_webhook,
            self.var_notify_secret,
            self.var_notify_auth,
            self.var_notify_risk,
            self.var_notify_verify,
            self.var_notify_fail,
            self.var_notify_success,
            self.var_notify_cooldown,
        )
        for var in tracked_vars:
            var.trace_add("write", lambda *_: self._on_config_var_changed())

    def _on_config_var_changed(self) -> None:
        if self._loading_form or self._destroyed:
            return
        self._set_settings_dirty(True)

    def _set_settings_dirty(self, dirty: bool) -> None:
        self._settings_dirty = bool(dirty)
        self.sidebar.set_dirty("settings", self._settings_dirty)
        self.settings_page.set_dirty_indicator(self._settings_dirty)

    # --- Delegation Methods (preserve full API compatibility) ---

    def _current_calendar_scope(self) -> tuple[str | None, tuple[str, ...], str | None, bool, bool]:
        return self.calendar_page.current_scope()

    def _shift_calendar_period(self, delta: int) -> None:
        self.calendar_page.shift_period(delta)

    def _reset_calendar_period(self) -> None:
        self.calendar_page.reset_period()

    def _on_calendar_day_clicked(self, date_str: str, *, toggle: bool = True) -> None:
        self.calendar_page.on_day_clicked(date_str, toggle=toggle)

    def _set_selected_day_mode(self, mode: str | None) -> None:
        self.calendar_page.set_selected_day_mode(mode)

    def _generate_random_period_plan_action(self) -> None:
        self.calendar_page.generate_random_period_plan_action()

    def _set_period_all_rate_action(self) -> None:
        self.calendar_page.set_period_all_rate_action()

    def _clear_period_plan_action(self) -> None:
        self.calendar_page.clear_period_plan_action()

    def _copy_calendar_day_detail(self) -> None:
        self.calendar_page.copy_day_detail()

    def _refresh_calendar_view(self) -> None:
        self.calendar_page.refresh_view()

    def _export_stats_csv_action(self) -> None:
        self.history_page.export_csv_action()

    def _refresh_schedule_async(self, silent: bool = False) -> None:
        self.schedule_page.refresh_schedule_async(silent=silent)

    # --- Logging & Thread Dispatch ---

    def _format_account_badge(self, account: AccountInfo | None) -> str:
        if account is not None:
            return f"已登录：{account.nickname} (userId={account.user_id})  |  MUSIC_U: {mask_secret(self.cfg.auth.music_u)}"
        if self.cfg.auth.music_u:
            return f"已配置 Cookie（MUSIC_U: {mask_secret(self.cfg.auth.music_u)}），点击“检查状态”验证"
        return "尚未配置登录凭证，请点击右侧“一键提取 Cookie”完成登录"

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if not self._destroyed:
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        if not self._destroyed:
            self._dispatcher.drain()

    def _poll_log_queue(self) -> None:
        if self._destroyed:
            return
        self._drain_ui_queue()
        if self._destroyed:
            return
        batch: list[tuple[str, str]] = []
        while True:
            try:
                item = self._log_queue.get_nowait()
            except queue.Empty:
                break
            if batch and batch[-1][0] == item[0]:
                batch[-1] = (item[0], batch[-1][1] + "\n" + item[1])
            else:
                batch.append(item)
        if batch:
            self.dashboard_page.append_log_batch(batch)
            self._log_line_count = len(self.dashboard_page.get_buffered_logs())
        self._after_id = self._timers.schedule("log_poll", 60, self._poll_log_queue)

    def _clear_log(self) -> None:
        self.dashboard_page.clear_logs()

    # --- Settings Scroll & Mousewheel ---

    def _sync_settings_scrollregion(self, _event: tk.Event | None = None) -> None:
        if self._destroyed:
            return

        def _flush() -> None:
            self._settings_scroll_after_id = None
            if self._destroyed:
                return
            bbox = self.settings_canvas.bbox("all")
            if bbox is not None:
                self.settings_canvas.configure(scrollregion=bbox)

        if not self.settings_canvas.cget("scrollregion"):
            _flush()
            return
        if self._settings_scroll_after_id is not None:
            return
        self._settings_scroll_after_id = self._timers.schedule("settings_scroll", 16, _flush)

    def _sync_settings_canvas_width(self, event: tk.Event) -> None:
        if self._destroyed or event.width == self._settings_canvas_width:
            return
        self._settings_canvas_width = event.width
        self.settings_canvas.itemconfigure(self._settings_canvas_window, width=event.width)

    def _bind_settings_mousewheel(self) -> None:
        if self._mousewheel_bound:
            return
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_all(seq, self._on_settings_mousewheel, add="+")
        self._mousewheel_bound = True
        self._bind_settings_spinboxes(self.settings_inner)

    def _bind_settings_spinboxes(self, parent: tk.Misc) -> None:
        for child in parent.winfo_children():
            if isinstance(child, ttk.Spinbox):
                for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    child.bind(seq, self._on_settings_mousewheel)
            self._bind_settings_spinboxes(child)

    def _is_in_settings_scroll_area(self, widget: object) -> bool:
        curr: object = widget
        while isinstance(curr, tk.Misc):
            if curr is self.settings_canvas or curr is self.settings_inner or curr is self.settings_vscroll:
                return True
            curr = curr.master
        return False

    def _on_settings_mousewheel(self, event: tk.Event) -> str | None:
        if self._destroyed:
            return None
        try:
            if self.notebook.select() != str(self.tab_settings):
                return None
        except tk.TclError:
            return None
        if not self._is_in_settings_scroll_area(event.widget):
            return None
        y0, y1 = self.settings_canvas.yview()
        if y0 <= 0.0 and y1 >= 1.0:
            return None
        event_num = getattr(event, "num", None)
        delta = getattr(event, "delta", 0)
        if event_num == 4:
            units = -3
        elif event_num == 5:
            units = 3
        elif delta:
            if sys.platform == "darwin":
                units = -int(delta) if abs(delta) >= 1 else (-1 if delta > 0 else 1)
            else:
                steps = int(delta / 120) or (1 if delta > 0 else -1)
                units = -3 * steps
        else:
            return None
        self.settings_canvas.yview_scroll(units, "units")
        return "break"

    # --- Credential Helpers ---

    def _toggle_music_u(self) -> None:
        self._show_music_u = not self._show_music_u
        self.entry_music_u.config(show="" if self._show_music_u else "*")
        self.btn_toggle_u.config(text="隐藏" if self._show_music_u else "显示")

    def _toggle_csrf(self) -> None:
        self._show_csrf = not self._show_csrf
        self.entry_csrf.config(show="" if self._show_csrf else "*")
        self.btn_toggle_csrf.config(text="隐藏" if self._show_csrf else "显示")

    def _parse_cookie_action(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        raw = self.var_raw_cookie.get().strip()
        if not raw:
            mb.showwarning("提示", "请先粘贴 Cookie / cURL / fetch / JSON 内容", parent=self.root)
            return
        music_u, csrf = extract_cookies_from_text(raw)
        if not music_u and not csrf:
            mb.showwarning("解析失败", "未在输入中找到 MUSIC_U 或 __csrf 字段", parent=self.root)
            return
        if music_u:
            self.var_music_u.set(music_u)
        if csrf:
            self.var_csrf.set(csrf)
        self.show_toast("Cookie 解析成功，请记得保存", tone="success")
        mb.showinfo("解析成功", f"已提取 MUSIC_U={mask_secret(music_u)}, __csrf={mask_secret(csrf)}", parent=self.root)

    def _fill_cookie_from_clipboard(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            mb.showwarning("剪贴板为空", "未读取到文本内容，请先复制后再试。", parent=self.root)
            return
        music_u, csrf = extract_cookies_from_text(text)
        if not music_u and not csrf:
            mb.showwarning("未识别到 Cookie", "剪贴板中未找到 MUSIC_U 或 __csrf。", parent=self.root)
            return
        self.var_raw_cookie.set("")
        if music_u:
            self.var_music_u.set(music_u)
        if csrf:
            self.var_csrf.set(csrf)
        self.show_toast("已从剪贴板填入 Cookie", tone="success")
        mb.showinfo(
            "提取成功",
            f"已填入 MUSIC_U={mask_secret(music_u)}, __csrf={mask_secret(csrf)}\n请点击“保存凭证与配置”生效。",
            parent=self.root,
        )

    # --- Config Loading / Validation / Saving ---

    def _load_config_into_form(self) -> None:
        self._loading_form = True
        try:
            self.var_music_u.set(self.cfg.auth.music_u)
            self.var_csrf.set(self.cfg.auth.csrf)
            self.var_raw_cookie.set(self.cfg.auth.raw_cookie)
            self.var_auto_refresh.set(self.cfg.auth.auto_refresh)

            strat = self.cfg.strategy
            self.var_enable_extra.set(strat.enable_extra)
            self.var_base_limit.set(strat.base_daily_limit)
            self.var_extra_limit.set(strat.extra_daily_limit)
            self.var_score_min.set(strat.score_min)
            self.var_score_max.set(strat.score_max)
            self.var_score_weights.set(", ".join(f"{w:g}" for w in strat.score_weights) if strat.score_weights else "")
            self.var_delay_min.set(f"{strat.delay_min_sec:g}")
            self.var_delay_max.set(f"{strat.delay_max_sec:g}")
            self.var_first_delay.set(strat.first_delay_enabled)
            self.var_shuffle_works.set(strat.shuffle_works)
            self.var_long_pause_prob.set(f"{strat.long_pause_prob:g}")
            self.var_max_streak.set(strat.max_consecutive_same_score)
            self.var_cooldown_hours.set(f"{strat.risk_cooldown_hours:g}")
            self.var_comment.set(strat.comment)
            self.var_sync_circle.set(strat.sync_yun_circle)
            self.var_random_skip_enabled.set(strat.random_skip_enabled)
            self.var_random_skip_prob.set(f"{strat.random_skip_prob:g}")
            self.var_max_skip_week.set(strat.max_skip_days_per_week)
            self.var_target_period_score.set(f"{strat.target_period_score:g}")
            if hasattr(self, "cal_target_score_var"):
                self.cal_target_score_var.set(f"{strat.target_period_score:g}")
            self.var_enable_multi_dim.set(strat.enable_multi_dimension)
            self.var_multi_dim_prob.set(f"{strat.multi_dim_prob:g}")
            self.var_multi_dim_names.set(", ".join(strat.multi_dimension_names or ["词曲", "编曲", "演唱"]))

            ntf = self.cfg.notify
            self.var_notify_enabled.set(ntf.enabled)
            self.var_notify_channel.set(ntf.channel_type)
            self.var_notify_webhook.set(ntf.webhook_url)
            self.var_notify_secret.set(ntf.secret)
            self.var_notify_auth.set(ntf.on_auth_expired)
            self.var_notify_risk.set(ntf.on_risk_control)
            self.var_notify_verify.set(ntf.on_needs_verify)
            self.var_notify_fail.set(ntf.on_partial_or_fail)
            self.var_notify_success.set(ntf.on_success_summary)
            self.var_notify_cooldown.set(f"{ntf.cooldown_minutes:g}")

            self.quick_dry_run.set(strat.dry_run)
            self.quick_extra.set(strat.enable_extra)
            self.quick_refresh.set(self.cfg.auth.auto_refresh)
            self.account_var.set(self._format_account_badge(None))
            self.cfg_path_var.set(f"配置文件: {self.cfg.config_path}")
        finally:
            self._loading_form = False
        self._set_settings_dirty(False)

    def _collect_and_validate_config(self) -> AppConfig:
        """Validate form values onto an isolated copy so failures never corrupt `self.cfg`."""
        weights_raw = self.var_score_weights.get().strip()
        weights = (
            [float(part.strip()) for part in weights_raw.replace("，", ",").split(",") if part.strip()]
            if weights_raw
            else None
        )
        dim_names_raw = self.var_multi_dim_names.get().strip()
        parsed_dims = [p.strip() for p in dim_names_raw.replace("，", ",").replace("/", ",").split(",") if p.strip()]
        return apply_validated_updates(
            self.cfg,
            auth_updates={
                "music_u": self.var_music_u.get().strip(),
                "csrf": self.var_csrf.get().strip(),
                "raw_cookie": self.var_raw_cookie.get().strip(),
                "auto_refresh": bool(self.var_auto_refresh.get()),
            },
            strategy_updates={
                "enable_extra": bool(self.var_enable_extra.get()),
                "base_daily_limit": int(self.var_base_limit.get()),
                "extra_daily_limit": int(self.var_extra_limit.get()),
                "score_min": int(self.var_score_min.get()),
                "score_max": int(self.var_score_max.get()),
                "score_weights": weights,
                "delay_min_sec": float(self.var_delay_min.get().strip() or "0"),
                "delay_max_sec": float(self.var_delay_max.get().strip() or "0"),
                "first_delay_enabled": bool(self.var_first_delay.get()),
                "shuffle_works": bool(self.var_shuffle_works.get()),
                "long_pause_prob": float(self.var_long_pause_prob.get().strip() or "0"),
                "max_consecutive_same_score": int(self.var_max_streak.get()),
                "risk_cooldown_hours": float(self.var_cooldown_hours.get().strip() or "0"),
                "comment": self.var_comment.get(),
                "sync_yun_circle": bool(self.var_sync_circle.get()),
                "random_skip_enabled": bool(self.var_random_skip_enabled.get()),
                "random_skip_prob": float(self.var_random_skip_prob.get().strip() or "0"),
                "max_skip_days_per_week": int(self.var_max_skip_week.get()),
                "target_period_score": float(self.var_target_period_score.get().strip() or "0"),
                "enable_multi_dimension": bool(self.var_enable_multi_dim.get()),
                "multi_dim_prob": float(self.var_multi_dim_prob.get().strip() or "0"),
                "multi_dimension_names": parsed_dims or ["词曲", "编曲", "演唱"],
            },
            notify_updates={
                "enabled": bool(self.var_notify_enabled.get()),
                "channel_type": self.var_notify_channel.get().strip().lower() or "generic",
                "webhook_url": self.var_notify_webhook.get().strip(),
                "secret": self.var_notify_secret.get().strip(),
                "on_auth_expired": bool(self.var_notify_auth.get()),
                "on_risk_control": bool(self.var_notify_risk.get()),
                "on_needs_verify": bool(self.var_notify_verify.get()),
                "on_partial_or_fail": bool(self.var_notify_fail.get()),
                "on_success_summary": bool(self.var_notify_success.get()),
                "cooldown_minutes": float(self.var_notify_cooldown.get().strip() or "0"),
            },
        )

    def apply_strategy_preset_to_form(self, preset_key: str, *, target_override: float | None = None) -> bool:
        """Populate Settings form controls from a built-in preset and mark config dirty."""
        preset = PRESET_BY_KEY.get(preset_key)
        if preset is None:
            return False
        vals = preset.values
        self.var_enable_extra.set(bool(vals["enable_extra"]))
        self.var_base_limit.set(int(vals["base_daily_limit"]))
        self.var_extra_limit.set(int(vals["extra_daily_limit"]))
        self.var_score_min.set(int(vals["score_min"]))
        self.var_score_max.set(int(vals["score_max"]))
        weights = vals.get("score_weights")
        self.var_score_weights.set(", ".join(f"{w:g}" for w in weights) if weights else "")
        self.var_delay_min.set(f"{vals['delay_min_sec']:g}")
        self.var_delay_max.set(f"{vals['delay_max_sec']:g}")
        self.var_first_delay.set(bool(vals["first_delay_enabled"]))
        self.var_shuffle_works.set(bool(vals["shuffle_works"]))
        self.var_long_pause_prob.set(f"{vals['long_pause_prob']:g}")
        self.var_max_streak.set(int(vals["max_consecutive_same_score"]))
        self.var_cooldown_hours.set(f"{vals['risk_cooldown_hours']:g}")
        self.var_random_skip_enabled.set(bool(vals["random_skip_enabled"]))
        self.var_random_skip_prob.set(f"{vals['random_skip_prob']:g}")
        self.var_max_skip_week.set(int(vals["max_skip_days_per_week"]))
        tgt = float(target_override) if (target_override is not None and target_override > 0) else float(vals["target_period_score"])
        self.var_target_period_score.set(f"{tgt:g}")
        self.var_enable_multi_dim.set(bool(vals["enable_multi_dimension"]))
        self._set_settings_dirty(True)
        self.show_toast(f"已填充预设「{preset.label}」，请点击保存配置生效", tone="info")
        return True

    def _maybe_show_onboarding_on_start(self) -> None:
        if self._destroyed or self.prefs.skip_onboarding or self.cfg.auth.music_u:
            return
        try:
            if not self.root.winfo_viewable():
                return
        except tk.TclError:
            return
        self.open_onboarding_wizard()

    def open_onboarding_wizard(self) -> OnboardingWizardDialog:
        def _set_skip(val: bool) -> None:
            self.prefs.skip_onboarding = bool(val)
            save_ui_prefs(self.cfg.storage.data_dir, self.prefs)

        return OnboardingWizardDialog(
            self.root,
            palette=self.palette,
            initial_target=resolve_effective_target_score(self.cfg),
            skip_default=self.prefs.skip_onboarding,
            on_import_cookie=self._open_cookie_login,
            on_paste_cookie=lambda: self.show_page("accounts"),
            on_apply_preset=lambda key, tgt: self.apply_strategy_preset_to_form(key, target_override=tgt),
            on_run_sim=self._start_offline_sim_async,
            on_skip_changed=_set_skip,
        )

    def _clear_recovery_banner(self) -> None:
        self._active_recovery_kind = ""
        self.dashboard_page.set_recovery_banner(False)

    def _show_recovery_for(self, kind: str, detail: str) -> None:
        import webbrowser

        self._active_recovery_kind = kind
        short = (detail or "").strip().replace("\n", " ")
        if len(short) > 130:
            short = short[:130] + "..."
        if kind == "auth_expired":
            self.dashboard_page.set_recovery_banner(
                True,
                badge="登录失效",
                detail=short or "Cookie 已失效，请重新提取登录。",
                tone="danger",
                actions=[
                    ("重新提取 Cookie", self._open_cookie_login),
                    ("前往账号管理", lambda: self.show_page("accounts")),
                ],
            )
        elif kind in {"risk_control", "risk_cooldown"}:
            self.dashboard_page.set_recovery_banner(
                True,
                badge="风控保护",
                detail=short or "已触发风控或处于冷却保护期，请勿高频重试。",
                tone="danger",
                actions=[
                    ("查看诊断与冷却", lambda: self.show_page("diagnostics")),
                    ("前往评定日历", lambda: self.show_page("calendar")),
                ],
            )
        elif kind == "needs_verify":
            self.dashboard_page.set_recovery_banner(
                True,
                badge="结果待核对",
                detail=short or "写入结果未知，请前往官网人工核对后再继续。",
                tone="danger",
                actions=[
                    ("复制待核对信息", lambda d=detail: (safe_copy(self.root, d, show_popup=False), self.show_toast("已复制待核对提示", tone="success"))),
                    ("前往历史记录", lambda: self.show_page("history")),
                    ("打开官网核对", lambda: webbrowser.open("https://music.163.com/")),
                ],
            )
        elif kind == "state_blocked":
            self.dashboard_page.set_recovery_banner(
                True,
                badge="状态异常",
                detail=short or "state.json 损坏或无权限，请前往诊断中心恢复。",
                tone="danger",
                actions=[("前往诊断中心恢复", lambda: self.show_page("diagnostics"))],
            )
        else:
            self._clear_recovery_banner()

    def _save_settings_action(self) -> bool:
        mb = _gui_attr("messagebox", messagebox)
        try:
            cfg = self._collect_and_validate_config()
            if cfg.auth.music_u:
                active = get_active_account(cfg)
                upsert_cookie_account(
                    cfg,
                    music_u=cfg.auth.music_u,
                    csrf=cfg.auth.csrf,
                    account_id=active.id if active else "",
                    set_active=True,
                )
            save_app_config(cfg)
            self.cfg = cfg
        except ValueError as exc:
            mb.showerror("配置校验失败", str(exc), parent=self.root)
            return False
        except Exception as exc:
            mb.showerror("保存失败", f"写入配置文件失败：{exc}", parent=self.root)
            return False

        self._set_settings_dirty(False)
        self.quick_extra.set(cfg.strategy.enable_extra)
        self.quick_refresh.set(cfg.auth.auto_refresh)
        self.account_var.set(self._format_account_badge(None))
        self._refresh_header_account_switcher()
        self._refresh_dashboard_cards()
        self.accounts_page.refresh_table()
        if hasattr(self, "cal_target_score_var"):
            self.cal_target_score_var.set(f"{cfg.strategy.target_period_score:g}")
        self._refresh_calendar_view()
        logger.info("已保存配置到 %s", cfg.config_path)
        self.show_toast("配置已保存", tone="success")

        notice = f"配置已保存至：\n{cfg.config_path}"
        total_limit = cfg.strategy.base_daily_limit + cfg.strategy.extra_daily_limit
        if total_limit > 30:
            notice += f"\n\n提示：当前每日总上限为 {total_limit} 首，建议控制在 20~25 首以内以降低风控概率。"
        mb.showinfo("保存成功", notice, parent=self.root)
        return True

    def _reload_config_action(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        if self._settings_dirty:
            if not mb.askyesno(
                "存在未保存修改",
                "当前有尚未保存的配置改动，重新加载将丢弃这些改动。\n确定继续重新加载吗？",
                parent=self.root,
            ):
                return
        try:
            self.cfg = load_config(self.cfg.config_path)
            self.store = ProgressStore(self.cfg.storage.data_dir)
            self._ensure_initial_account_in_memory()
            self._load_config_into_form()
            self._refresh_header_account_switcher()
            self._refresh_dashboard_cards()
            self.accounts_page.refresh_table()
            self._refresh_stats_view(force=True)
            self.diagnostics_page.refresh_health()
            logger.info("已重新加载配置: %s", self.cfg.config_path)
            self.show_toast("已重新加载配置", tone="info")
        except Exception as exc:
            mb.showerror("加载失败", str(exc), parent=self.root)

    # --- Accounts & Header Switcher ---

    def _ensure_initial_account_in_memory(self) -> None:
        if not self.cfg.auth.music_u or self.cfg.accounts or self.cfg.env_auth_overrides:
            return
        if self._state_blocked:
            return
        try:
            state_accounts = self.store.load_state().get("accounts", {})
        except StorageError:
            return
        user_id = ""
        nickname = ""
        if isinstance(state_accounts, dict) and len(state_accounts) == 1:
            only_uid, only_acc = next(iter(state_accounts.items()))
            if str(only_uid) != "default":
                user_id = str(only_uid)
            if isinstance(only_acc, dict) and only_acc.get("nickname"):
                nickname = str(only_acc["nickname"])
        upsert_cookie_account(
            self.cfg,
            music_u=self.cfg.auth.music_u,
            csrf=self.cfg.auth.csrf,
            name=nickname or "默认账号",
            user_id=user_id,
            nickname=nickname,
            set_active=True,
        )

    def _refresh_header_account_switcher(self) -> None:
        if not hasattr(self, "header_account_combo"):
            return
        self._header_account_id_map = {}
        labels: list[str] = []
        active = get_active_account(self.cfg)
        active_label = ""
        for acc in self.cfg.accounts:
            display = acc.name
            if display in self._header_account_id_map:
                display = f"{acc.name} ({acc.user_id or acc.id})"
            self._header_account_id_map[display] = acc.id
            labels.append(display)
            if active is not None and acc.id == active.id:
                active_label = display
        if labels:
            self.header_account_combo.config(values=labels, state="disabled" if self._running else "readonly")
            self.header_account_var.set(active_label or labels[0])
        else:
            self.header_account_combo.config(values=[], state="disabled")
            self.header_account_var.set("无保存账号")

        if active is not None:
            self.card_account_var.set(active.name)
            sub = active.nickname or (f"UID {active.user_id}" if active.user_id else "已配置凭证")
            self.card_account_sub_var.set(sub)
            self.header_status_badge_var.set("已配置")
            self.header_status_badge.set_tone("info", self.palette)
        elif self.cfg.auth.music_u:
            self.card_account_var.set("已配置")
            self.card_account_sub_var.set(f"MUSIC_U {mask_secret(self.cfg.auth.music_u)}")
            self.header_status_badge_var.set("已配置")
            self.header_status_badge.set_tone("info", self.palette)
        else:
            self.card_account_var.set("暂无数据")
            self.card_account_sub_var.set("请提取 Cookie 登录")
            self.header_status_badge_var.set("未登录")
            self.header_status_badge.set_tone("neutral", self.palette)

    def _refresh_dashboard_cards(self) -> None:
        if self._state_blocked:
            self.card_weekly_var.set("暂无数据")
            self.card_period_var.set("暂无数据")
            self.card_period_sub_var.set("状态文件异常")
            return
        scope = resolve_account_scope(self.cfg)
        uid = scope.record_user_id
        target_pts = resolve_effective_target_score(self.cfg)
        if uid and not scope.strict_empty:
            ws = self.store.get_account_weekly_score_for_week(uid, get_week_id())
            ps, _p_idx = self.store.get_account_period_score(uid)
            self.card_weekly_var.set(f"{ws:g}" if ws is not None else "暂无数据")
            if ps is not None:
                self.card_period_var.set(f"{ps:g}")
                gap = target_pts - ps
                self.card_period_sub_var.set(
                    f"目标 {target_pts:g} 分 · 已达标 ✓"
                    if gap <= 0
                    else f"距目标 {target_pts:g} 分差 {gap:g} 分"
                )
            else:
                self.card_period_var.set("暂无数据")
                self.card_period_sub_var.set(f"目标 {target_pts:g} 分 · 待同步")
        else:
            self.card_weekly_var.set("暂无数据")
            self.card_period_var.set("暂无数据")
            self.card_period_sub_var.set(f"目标 {target_pts:g} 分")

        if not self._running:
            try:
                cd = self.store.get_active_risk_cooldown(uid, strict_empty=scope.strict_empty)
            except StorageError:
                cd = None
            if cd is not None and self._active_recovery_kind in {"", "risk_cooldown"}:
                _cd_uid, until_cst, reason = cd
                self._show_recovery_for(
                    "risk_cooldown",
                    f"当前处于风控冷却保护期（至 {until_cst} UTC+8）：{reason or '暂停自动请求'}",
                )
            elif cd is None and self._active_recovery_kind == "risk_cooldown":
                self._clear_recovery_banner()

    def _on_header_account_selected(self, _event: object | None = None) -> None:
        if self._running:
            return
        label = self.header_account_var.get()
        acc_id = self._header_account_id_map.get(label)
        if not acc_id:
            return
        active = get_active_account(self.cfg)
        if active is not None and active.id == acc_id:
            return
        self._switch_active_account(acc_id)

    def _switch_active_account(self, account_id: str) -> None:
        mb = _gui_attr("messagebox", messagebox)
        try:
            acc = switch_cookie_account(self.cfg, account_id)
        except KeyError as exc:
            mb.showerror("切换失败", str(exc), parent=self.root)
            return
        save_app_config(self.cfg)
        self._apply_active_account_to_ui(acc, reset_cards=True)
        logger.info("已切换当前账号: %s (MUSIC_U=%s)", acc.name, mask_secret(acc.music_u))
        self.show_toast(f"已切换账号：{acc.name}", tone="success")

    def _apply_active_account_to_ui(self, acc: CookieAccount | None, *, reset_cards: bool = False) -> None:
        self._load_config_into_form()
        self._refresh_header_account_switcher()
        if acc is not None and (acc.user_id or acc.nickname):
            self.account_var.set(
                f"当前：{acc.name}"
                + (f" ({acc.nickname}, userId={acc.user_id})" if acc.user_id else "")
                + f"  |  MUSIC_U: {mask_secret(acc.music_u)}"
            )
        if reset_cards:
            self.card_base_var.set("待检查")
            if not self._state_blocked:
                self._clear_recovery_banner()
            self._refresh_dashboard_cards()
        self.accounts_page.refresh_table()
        self._refresh_stats_view(force=True)

    def _open_cookie_manager(self) -> None:
        if self._running:
            return
        self._ensure_initial_account_in_memory()
        CookieManagerDialog(
            self.root,
            self.cfg,
            palette=self.palette,
            on_accounts_changed=lambda switched_id: self._apply_active_account_to_ui(
                get_active_account(self.cfg),
                reset_cards=(switched_id is not None),
            ),
        )

    # --- Stats & History Sync ---

    def _on_history_search_now(self) -> None:
        """Refresh ONLY the paginated history table — never recompute report, charts, or calendar."""
        self._stats_search_after_id = None
        if self._state_blocked or self._destroyed:
            return
        self.history_page._reset_page_and_refresh()

    def _on_stats_search_changed(self, _event: object | None = None) -> None:
        self._stats_search_after_id = self._timers.schedule(
            "stats_search",
            180,
            self._on_history_search_now,
        )

    def _refresh_stats_view(self, *, force: bool = False) -> None:
        self._stats_search_after_id = None
        if self._state_blocked:
            return
        current_week = get_week_id()
        avail_weeks = self.store.get_available_weeks()
        weeks = sorted({current_week, *avail_weeks}, reverse=True)
        self.week_combo["values"] = weeks
        selected = self.week_var.get()
        if selected not in weeks:
            selected = current_week
            self.week_var.set(selected)

        # Populate shared account filter dropdowns from saved accounts + indexed user ids
        self._stats_account_uid_map = {"全部账号": ""}
        uid_labels: dict[str, str] = {}
        for acc in self.cfg.accounts:
            if acc.user_id:
                uid_labels[acc.user_id] = f"{acc.name} ({acc.user_id})"
        try:
            state_accs = self.store.load_state().get("accounts", {})
            if isinstance(state_accs, dict):
                for uid, acc_entry in state_accs.items():
                    if uid and uid != "default" and uid not in uid_labels:
                        nick = str(acc_entry.get("nickname") or uid) if isinstance(acc_entry, dict) else uid
                        uid_labels[uid] = f"{nick} ({uid})"
        except StorageError:
            pass
        filter_values = ["全部账号"]
        for uid, label in uid_labels.items():
            filter_values.append(label)
            self._stats_account_uid_map[label] = uid

        self.stats_account_combo["values"] = filter_values
        sel_acc_label = self.stats_account_var.get()
        if sel_acc_label not in self._stats_account_uid_map:
            sel_acc_label = "全部账号"
            self.stats_account_var.set(sel_acc_label)

        self.history_account_combo["values"] = filter_values
        hist_acc_label = self.history_account_var.get()
        if hist_acc_label not in self._stats_account_uid_map:
            self.history_account_var.set("全部账号")

        filter_uid = self._stats_account_uid_map.get(sel_acc_label, "") or None
        search_q = self.stats_search_var.get().strip().lower()
        scope = resolve_account_scope(self.cfg)
        active_uid = scope.record_user_id
        strict_empty = scope.strict_empty
        today = now_cst().strftime("%Y-%m-%d")
        sig = (
            selected,
            filter_uid or "",
            search_q,
            active_uid or "",
            strict_empty,
            today,
            self.store.mutation_seq,
            self.store.get_total_count(),
        )
        if not force and sig == self._stats_render_sig:
            self._refresh_calendar_view()
            return
        self._stats_render_sig = sig

        self.stats_page.refresh_charts_and_report(
            selected_week=selected,
            filter_uid=filter_uid,
        )
        self.history_page.refresh_from_store()

        today_base = 0
        today_extra = 0
        if not strict_empty:
            today_recs = self.store.get_records_for_dates([today], user_id=active_uid, strict_empty=False)
            for rec in today_recs:
                if rec.success and not rec.dry_run:
                    if rec.task_kind == "extra":
                        today_extra += 1
                    else:
                        today_base += 1

        self.card_local_var.set(f"{today_base} / {today_extra}")
        self.card_local_sub_var.set(f"本地提交：{today_base} 基础 / {today_extra} 额外")
        self._refresh_dashboard_cards()
        self._refresh_calendar_view()

    def _copy_markdown_report(self) -> None:
        if not self._last_markdown:
            self._refresh_stats_view(force=True)
        safe_copy(self.root, self._last_markdown, show_popup=False)
        self.show_toast("Markdown 周报已复制到剪贴板", tone="success")

    def _copy_inspect_json(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        if not self._last_inspect_json:
            mb.showinfo("提示", "请先点击“拉取脱敏 JSON”", parent=self.root)
            return
        safe_copy(self.root, self._last_inspect_json, show_popup=False)
        self.show_toast("脱敏 JSON 已复制到剪贴板", tone="success")

    # --- Busy State & API Client ---

    def _set_busy(self, running: bool, state_text: str) -> None:
        self._running = running
        self.card_state_var.set(state_text)
        st = "disabled" if running else "normal"
        for btn in (
            self.start_btn,
            self.preview_btn,
            self.dash_status_btn,
            self.sim_btn,
            self.status_btn,
            self.refresh_btn,
            self.qr_btn,
            self.inspect_btn,
            self.cookie_mgr_btn,
        ):
            btn.config(state=st)
        self.stop_btn.config(state="normal" if running else "disabled")
        self.header_account_combo.config(state="disabled" if (running or not self.cfg.accounts) else "readonly")

    def _close_cached_client(self) -> None:
        if self._client_cache is not None:
            _key, old_client = self._client_cache
            self._client_cache = None
            old_client.close()

    def _build_client(self, stop_event: threading.Event | None = None) -> NeteasePartnerClient:
        key = (self.cfg.auth.music_u.strip(), self.cfg.auth.csrf.strip())
        if stop_event is None and self._client_cache is not None and self._client_cache[0] == key:
            return self._client_cache[1]
        client = NeteasePartnerClient(api_config=self.cfg.api, music_u=key[0], csrf=key[1], stop_event=stop_event)
        if stop_event is None:
            self._close_cached_client()
            self._client_cache = (key, client)
        return client

    # --- Login Dialogs ---

    def _open_cookie_login(self) -> None:
        if self._running:
            return
        CookieLoginDialog(
            self.root,
            self.cfg,
            palette=self.palette,
            on_success=self._on_cookie_login_success,
            on_open_settings=lambda: self.show_page("accounts"),
        )

    def _on_cookie_login_success(
        self,
        music_u: str,
        csrf: str,
        account: AccountInfo | None,
        *,
        show_popup: bool = True,
    ) -> None:
        mb = _gui_attr("messagebox", messagebox)
        self.store.clear_risk_cooldown(account.user_id if account else None)
        upsert_cookie_account(
            self.cfg,
            music_u=music_u,
            csrf=csrf,
            user_id=account.user_id if account else "",
            nickname=account.nickname if account else "",
            set_active=True,
        )
        self.cfg.loaded_from_file = True
        self._loading_form = True
        try:
            self.var_music_u.set(music_u)
            self.var_csrf.set(csrf)
            self.var_raw_cookie.set("")
        finally:
            self._loading_form = False
        self.account_var.set(self._format_account_badge(account))
        self._refresh_header_account_switcher()
        self.accounts_page.refresh_table()
        self._refresh_stats_view(force=True)
        logger.info(
            "Cookie 提取并保存成功: %s (MUSIC_U=%s, __csrf=%s)",
            self.cfg.config_path,
            mask_secret(music_u),
            mask_secret(csrf),
        )
        self.show_toast("Cookie 提取并保存成功", tone="success")
        if show_popup:
            nick = account.nickname if account else "已保存（请点击“检查状态”确认昵称）"
            mb.showinfo("登录成功", f"账号：{nick}\n凭证已保存至 {self.cfg.config_path}", parent=self.root)

    def _open_qr_login(self) -> None:
        if self._running:
            return
        QrLoginDialog(
            self.root,
            self.cfg,
            palette=self.palette,
            on_success=self._on_cookie_login_success,
            on_switch_cookie=lambda: self.show_page("accounts"),
        )

    # --- Async Operations (delegated to AppController) ---

    def _check_status_async(self) -> None:
        self.controller.check_status_async()

    def _on_auth_status_error(self, title: str, message: str, state_label: str) -> None:
        self.header_status_badge_var.set(state_label)
        self.header_status_badge.set_tone("danger", self.palette)
        self._show_recovery_for("risk_control" if "风控" in state_label or "风控" in title else "auth_expired", message)
        self._on_simple_error(title, message, state_label)

    def _refresh_cookie_async(self) -> None:
        self.controller.refresh_cookie_async()

    def _inspect_async(self) -> None:
        self.controller.inspect_async()

    def _on_simple_error(self, title: str, message: str, state_label: str) -> None:
        mb = _gui_attr("messagebox", messagebox)
        logger.error("%s: %s", title, message)
        self._set_busy(False, state_label)
        self.dashboard_page.set_last_run_result(title, "danger", message, now_cst().strftime("%Y-%m-%d %H:%M:%S"))
        self.show_toast(f"{title}：{message[:60]}", tone="danger")
        mb.showerror(title, message, parent=self.root)

    def _on_progress(self, prog: RunnerProgress) -> None:
        def _apply() -> None:
            if prog.total > 0:
                pct = min(100.0, max(0.0, (prog.current / prog.total) * 100.0))
                self.progress_bar.configure(maximum=100, value=pct)
                self.progress_pct_var.set(f"{int(round(pct))}%")
            if prog.phase == "wait" and prog.remaining_sec > 0:
                self.progress_var.set(f"{prog.label} · 剩余 {prog.remaining_sec:.0f}s")
            elif prog.phase == "account_switch" and prog.remaining_sec > 0:
                self.progress_var.set(f"{prog.label} · 等待 {prog.remaining_sec:.0f}s")
            elif prog.phase == "done":
                self.progress_bar.configure(value=100)
                self.progress_pct_var.set("100%")
                self.progress_var.set(prog.label or "已完成")
            else:
                self.progress_var.set(prog.label or "执行中...")

        self._dispatch(_apply)

    def _start_readonly_preview_async(self) -> None:
        """Strictly read-only preview (dry_run=True, auto_refresh=False, never alters formal state)."""
        self.controller.start_run_async(from_autorun=True, force_dry_run=True)

    def _start_offline_sim_async(self) -> None:
        self.controller.start_offline_sim_async()

    def _start_run_async(self, *, from_autorun: bool = False, force_dry_run: bool = False) -> None:
        self.controller.start_run_async(from_autorun=from_autorun, force_dry_run=force_dry_run)

    def _on_batch_run_finished(self, batch: BatchRunSummary) -> None:
        mb = _gui_attr("messagebox", messagebox)
        ts = now_cst().strftime("%Y-%m-%d %H:%M:%S")
        self._refresh_stats_view(force=True)
        self.diagnostics_page.refresh_health()
        if batch.outcome in {OUTCOME_SUCCESS, OUTCOME_SKIPPED}:
            self.progress_bar.configure(value=100)
            self.progress_pct_var.set("100%")
        self.progress_var.set(batch.message)

        has_risk = batch.exit_code == EXIT_RISK_CONTROL or any(
            s.exit_code == EXIT_RISK_CONTROL or s.cooldown_blocked for s in batch.summaries
        )
        has_auth = batch.exit_code == EXIT_AUTH_EXPIRED or any(
            s.exit_code == EXIT_AUTH_EXPIRED for s in batch.summaries
        )

        if batch.needs_manual_verify or batch.outcome == OUTCOME_NEEDS_VERIFY:
            self._set_busy(False, "结果待核对")
            self.dashboard_page.set_last_run_result("结果待核对", "danger", batch.message, ts)
            self._show_recovery_for("needs_verify", batch.message)
            mb.showerror("结果待核对（已停止）", batch.message, parent=self.root)
        elif batch.lock_blocked:
            self._set_busy(False, "已有任务运行")
            self.dashboard_page.set_last_run_result("互斥保护", "warning", batch.message, ts)
            mb.showwarning("互斥保护", batch.message, parent=self.root)
        elif batch.cancelled or batch.outcome == OUTCOME_CANCELLED:
            self._set_busy(False, "已主动取消")
            self.dashboard_page.set_last_run_result("已主动取消", "warning", batch.message, ts)
        elif batch.outcome == OUTCOME_PARTIAL_SUCCESS:
            self._set_busy(False, "部分成功")
            self.dashboard_page.set_last_run_result("部分成功", "warning", batch.message, ts)
            if has_risk:
                self._show_recovery_for("risk_control", batch.message)
            elif has_auth:
                self._show_recovery_for("auth_expired", batch.message)
            mb.showwarning("多账号部分成功", batch.message, parent=self.root)
        elif batch.outcome == OUTCOME_PROTECTED_STOP:
            self._set_busy(False, "保护性中止")
            self.dashboard_page.set_last_run_result("保护性中止", "warning", batch.message, ts)
            if has_risk:
                self._show_recovery_for("risk_control", batch.message)
            elif has_auth:
                self._show_recovery_for("auth_expired", batch.message)
            mb.showwarning("保护性中止", batch.message, parent=self.root)
        elif batch.exit_code != 0 or batch.outcome == OUTCOME_FAILED:
            self._set_busy(False, "执行失败")
            self.dashboard_page.set_last_run_result("执行失败", "danger", batch.message, ts)
            if has_risk:
                self._show_recovery_for("risk_control", batch.message)
            elif has_auth:
                self._show_recovery_for("auth_expired", batch.message)
            mb.showerror("多账号执行异常", batch.message, parent=self.root)
        elif batch.outcome == OUTCOME_SKIPPED:
            self._set_busy(False, "今日休息跳过")
            self.dashboard_page.set_last_run_result("计划跳过", "info", batch.message, ts)
            self._clear_recovery_banner()
            self._refresh_dashboard_cards()
            if bool(self.quick_auto_close.get()):
                logger.info("全部账号按计划休息跳过，5 秒后将自动关闭窗口")
                self._tick_auto_close(5)
        else:
            self._set_busy(False, "已完成")
            self.dashboard_page.set_last_run_result("执行成功", "success", batch.message, ts)
            self._clear_recovery_banner()
            self._refresh_dashboard_cards()
            self.show_toast("多账号任务已完成", tone="success")
            if bool(self.quick_auto_close.get()) and batch.error_accounts == 0:
                logger.info("多账号任务已完成，5 秒后将自动关闭窗口（取消勾选“完成后自动关闭”可中止关闭）")
                self._tick_auto_close(5)

    def _begin_auto_run(self, remaining_sec: int) -> None:
        if self._destroyed or self._running:
            return
        if remaining_sec > 0:
            if not self._autorun_pending:
                self._autorun_pending = True
                logger.info("开机自启动：等待 %d 秒待网络就绪后自动开始评分（可点击“停止任务”取消）", remaining_sec)
            self.card_state_var.set(f"自启等待 ({remaining_sec}s)")
            self.stop_btn.config(state="normal")
            self._autorun_after_id = self._timers.schedule(
                "autorun",
                1000,
                lambda: self._begin_auto_run(remaining_sec - 1),
            )
            return
        self._autorun_pending = False
        self._autorun_after_id = None
        logger.info("开机自启动：开始自动执行每日评分任务...")
        self._start_run_async(from_autorun=True)

    def _tick_auto_close(self, remaining_sec: int) -> None:
        if self._destroyed or self._running:
            self._autoclose_after_id = None
            return
        if not self.quick_auto_close.get():
            self._autoclose_after_id = None
            self.card_state_var.set("已完成")
            logger.info("已取消勾选“完成后自动关闭”，保留窗口。")
            return
        if remaining_sec <= 0:
            self._autoclose_after_id = None
            logger.info("任务已完成，正在自动关闭窗口。")
            self._on_close(prompt_unsaved=False)
            return
        self.card_state_var.set(f"已完成 ({remaining_sec}s 后关闭)")
        self._autoclose_after_id = self._timers.schedule(
            "autoclose",
            1000,
            lambda: self._tick_auto_close(remaining_sec - 1),
        )

    def _stop_run(self) -> None:
        if self._autorun_after_id is not None:
            self._timers.cancel("autorun")
            self._autorun_after_id = None
            self._autorun_pending = False
            self.card_state_var.set("已取消自启")
            self.stop_btn.config(state="disabled")
            logger.warning("已取消本次开机自启动任务。")
            return
        if self._autoclose_after_id is not None:
            self._timers.cancel("autoclose")
            self._autoclose_after_id = None
            self.card_state_var.set("已完成")
            logger.info("已中止自动关闭倒计时。")
        if self._stop_event is not None and not self._stop_event.is_set():
            self._stop_event.set()
            self.card_state_var.set("正在停止...")
            self.stop_btn.config(state="disabled")
            logger.warning("正在请求安全停止任务...")

    def _on_run_finished(self, summary: RunSummary) -> None:
        mb = _gui_attr("messagebox", messagebox)
        ts = now_cst().strftime("%Y-%m-%d %H:%M:%S")
        if (not summary.dry_run) and summary.account is not None:
            upsert_cookie_account(
                self.cfg,
                music_u=self.cfg.auth.music_u,
                csrf=self.cfg.auth.csrf,
                user_id=summary.account.user_id,
                nickname=summary.account.nickname,
                set_active=True,
            )
            self._refresh_header_account_switcher()
            self.account_var.set(self._format_account_badge(summary.account))
        if not summary.dry_run:
            if summary.weekly_score is not None:
                self.card_weekly_var.set(f"{summary.weekly_score:g}")
            if summary.period_score is not None:
                self.card_period_var.set(f"{summary.period_score:g}")
            if not summary.cancelled and summary.exit_code == 0 and not summary.skipped_by_plan:
                self.card_base_var.set("已完成" if summary.base_completed else "未完成")

        self._refresh_stats_view(force=True)
        self.diagnostics_page.refresh_health()
        msg_text = summary.message or (
            f"{'[演练] ' if summary.dry_run else ''}基础 {summary.base_submitted} / 额外 {summary.extra_submitted} / 失败 {summary.failed_count}"
        )
        self.progress_var.set(msg_text)

        # Auto-close is STRICTLY allowed only on clean OUTCOME_SUCCESS or OUTCOME_SKIPPED.
        if summary.cancelled or summary.outcome == OUTCOME_CANCELLED:
            self._set_busy(False, "已主动取消")
            self.dashboard_page.set_last_run_result("已主动取消", "warning", msg_text, ts)
        elif summary.needs_manual_verify or summary.outcome == OUTCOME_NEEDS_VERIFY or summary.exit_code == EXIT_NEEDS_VERIFY:
            self._set_busy(False, "结果待核对")
            self.dashboard_page.set_last_run_result("结果待核对", "danger", msg_text, ts)
            self._show_recovery_for("needs_verify", msg_text)
            mb.showerror("结果待核对（已停止）", msg_text, parent=self.root)
        elif summary.lock_blocked or summary.exit_code == EXIT_LOCKED:
            self._set_busy(False, "已有任务运行")
            self.dashboard_page.set_last_run_result("互斥保护", "warning", msg_text, ts)
            mb.showwarning("互斥保护", msg_text, parent=self.root)
        elif summary.skipped_by_plan or summary.outcome == OUTCOME_SKIPPED:
            self._set_busy(False, "今日休息跳过")
            self.dashboard_page.set_last_run_result("计划跳过", "info", msg_text, ts)
            self._clear_recovery_banner()
            if bool(self.quick_auto_close.get()):
                logger.info("今日按计划休息跳过，5 秒后将自动关闭窗口")
                self._tick_auto_close(5)
        elif summary.exit_code == EXIT_AUTH_EXPIRED:
            self._set_busy(False, "登录失效")
            self.header_status_badge_var.set("登录失效")
            self.header_status_badge.set_tone("danger", self.palette)
            self.dashboard_page.set_last_run_result("登录失效", "danger", msg_text, ts)
            self._show_recovery_for("auth_expired", msg_text)
            mb.showerror("登录态失效", msg_text, parent=self.root)
        elif summary.exit_code == EXIT_RISK_CONTROL:
            self._set_busy(False, "触发风控")
            self.header_status_badge_var.set("触发风控")
            self.header_status_badge.set_tone("danger", self.palette)
            self.dashboard_page.set_last_run_result("触发风控", "danger", msg_text, ts)
            self._show_recovery_for("risk_control", msg_text)
            mb.showerror("触发风控拦截", msg_text, parent=self.root)
        elif summary.circuit_broken or summary.outcome == OUTCOME_PROTECTED_STOP:
            self._set_busy(False, "保护性中止")
            self.dashboard_page.set_last_run_result("保护性中止", "warning", msg_text, ts)
            mb.showwarning("保护性中止", msg_text, parent=self.root)
        elif summary.outcome == OUTCOME_PARTIAL_SUCCESS:
            self._set_busy(False, "部分成功")
            self.dashboard_page.set_last_run_result("部分成功", "warning", msg_text, ts)
            mb.showwarning("部分成功（存在失败项）", msg_text, parent=self.root)
        elif summary.exit_code != 0 or summary.outcome == OUTCOME_FAILED:
            self._set_busy(False, "执行失败")
            self.dashboard_page.set_last_run_result("执行失败", "danger", msg_text, ts)
            mb.showerror("执行失败", msg_text, parent=self.root)
        else:
            label = "演练完成" if summary.dry_run else "已完成"
            self._set_busy(False, label)
            self.dashboard_page.set_last_run_result(label, "success", msg_text, ts)
            self._clear_recovery_banner()
            self._refresh_dashboard_cards()
            self.show_toast(f"{label}：{summary.base_submitted} 基础 / {summary.extra_submitted} 额外", tone="success")
            if bool(self.quick_auto_close.get()):
                logger.info("任务已完成，5 秒后将自动关闭窗口（取消勾选“完成后自动关闭”可中止关闭）")
                self._tick_auto_close(5)

    # --- Safe Shutdown ---

    def _on_close(self, *, prompt_unsaved: bool = False) -> bool:
        if prompt_unsaved and self._settings_dirty and not self._destroyed:
            mb = _gui_attr("messagebox", messagebox)
            choice = mb.askyesnocancel(
                "未保存的配置修改",
                "检测到「系统设置」或「账号管理」中有尚未保存的修改。\n\n"
                "点击「是」保存后退出；\n"
                "点击「否」放弃修改直接退出；\n"
                "点击「取消」返回窗口继续编辑。",
                parent=self.root,
            )
            if choice is None:
                return False
            if choice is True:
                if not self._save_settings_action():
                    return False

        self._destroyed = True
        if self._stop_event is not None:
            self._stop_event.set()
        self._close_cached_client()
        self._capture_window_geometry()
        self._save_prefs()

        self.calendar_page.hide_tooltip()
        self.stats_page.hide_tooltips()
        self.toast.hide()
        self._timers.cancel_all()
        self._dispatcher.close()
        self._after_id = None
        self._sched_after_id = None
        self._autorun_after_id = None
        self._autoclose_after_id = None
        self._settings_scroll_after_id = None
        self._stats_search_after_id = None

        if self._mousewheel_bound:
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                try:
                    self.root.unbind_all(seq)
                except tk.TclError:
                    pass
            self._mousewheel_bound = False

        root_logger = logging.getLogger("ncmp_auto")
        if self._queue_handler in root_logger.handlers:
            root_logger.removeHandler(self._queue_handler)
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        return True


def launch_gui(
    config_path: str | Path | None = None,
    debug: bool = False,
    *,
    auto_run: bool = False,
    auto_close: bool = False,
    startup_delay_sec: int = 0,
    all_accounts: bool = False,
) -> int:
    """Create the Tk root window, restore geometry/theme prefs, and run the desktop event loop."""
    ensure_utf8_stdio()
    enable_windows_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    app = NcmpGuiApp(
        root,
        config_path=config_path,
        debug=debug,
        auto_run=auto_run,
        auto_close=auto_close,
        startup_delay_sec=startup_delay_sec,
        all_accounts=all_accounts,
    )
    root.update_idletasks()
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    if app.prefs.remember_geometry:
        win_w, win_h, pos_x, pos_y = clamp_window_geometry(
            app.prefs.window_width,
            app.prefs.window_height,
            app.prefs.window_x,
            app.prefs.window_y,
            screen_w,
            screen_h,
        )
    else:
        win_w, win_h, pos_x, pos_y = clamp_window_geometry(
            DEFAULT_WIDTH,
            DEFAULT_HEIGHT,
            None,
            None,
            screen_w,
            screen_h,
        )
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
    root.deiconify()
    root.lift()
    root.focus_force()
    try:
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False) if not app._destroyed else None)
    except tk.TclError:
        pass
    root.mainloop()
    return 0
