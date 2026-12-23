"""Native desktop GUI (`tkinter` + `ttk`) for `ncmp-auto`."""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Callable, Sequence

if __package__ in (None, ""):
    _src_dir = str(Path(__file__).resolve().parents[1])
    if _src_dir not in sys.path:
        sys.path.insert(0, _src_dir)
    __package__ = "ncmp_auto"

from . import __version__
from .api import (
    AccountInfo,
    ApiRequestError,
    AuthExpiredError,
    DailyTaskInfo,
    NeteasePartnerClient,
    RiskControlError,
)
from .config import (
    AppConfig,
    load_config,
    mask_secret,
    save_app_config,
    save_cookies,
)
from .cookie_extractor import (
    BrowserCandidate,
    CookieExtractCancelled,
    CookieExtractError,
    extract_cookie_via_browser,
    extract_cookies_from_text,
    find_chromium_browsers,
)
from .logger import CST, ensure_utf8_stdio, setup_logging
from .qrcode_gen import encode_qr_matrix
from .runner import (
    EXIT_AUTH_EXPIRED,
    EXIT_RISK_CONTROL,
    RunSummary,
    TaskRunner,
)
from .scheduler import (
    AutostartStatus,
    ScheduleStatus,
    SchedulerError,
    default_project_dir,
    disable_autostart,
    enable_autostart,
    install_daily_task,
    query_autostart,
    query_daily_task,
    remove_daily_task,
    resolve_silent_python,
    validate_daily_time,
)
from .storage import ProgressStore, format_interval_label, format_weekly_report, get_week_id, now_cst
from .strategy import RatingStrategy

logger = logging.getLogger("ncmp_auto.gui")

# Palette
BG_APP = "#F6F7F9"
BG_CARD = "#FFFFFF"
BORDER_COLOR = "#E2E6EC"
ACCENT_RED = "#C20C0C"
ACCENT_RED_DARK = "#9E0A0A"
TEXT_PRIMARY = "#1F2329"
TEXT_SECONDARY = "#646A73"
COLOR_INFO = "#1F2329"
COLOR_WARN = "#B86E00"
COLOR_ERR = "#C20C0C"
COLOR_DEBUG = "#646A73"
COLOR_OK = "#1E7F43"


class _GUICSTFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime("%H:%M:%S")


class QueueLogHandler(logging.Handler):
    """Thread-safe logging handler that pushes formatted records into a Queue."""

    def __init__(self, log_queue: queue.Queue[tuple[str, str]]) -> None:
        super().__init__()
        self.log_queue = log_queue
        self.setFormatter(_GUICSTFormatter("[%(asctime)s] [%(levelname)s] %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.log_queue.put_nowait((record.levelname, msg))
        except Exception:
            self.handleError(record)


def _enable_windows_dpi_awareness() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _open_directory(path: Path) -> None:
    target = path.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _safe_copy(widget: tk.Misc, text: str, title: str = "提示", notice: str = "已复制到剪贴板") -> None:
    widget.clipboard_clear()
    widget.clipboard_append(text)
    widget.update_idletasks()
    messagebox.showinfo(title, notice, parent=widget.winfo_toplevel())


class QrLoginDialog(tk.Toplevel):
    """Modal dialog handling NetEase QR-code login in background threads."""

    def __init__(
        self,
        parent: tk.Misc,
        cfg: AppConfig,
        on_success: Callable[[str, str, AccountInfo | None], None],
        on_switch_cookie: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("网易云音乐扫码登录")
        self.configure(bg=BG_CARD)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self.cfg = cfg
        self.on_success = on_success
        self.on_switch_cookie = on_switch_cookie
        self._closed = threading.Event()
        self._client = NeteasePartnerClient(api_config=cfg.api)
        self._login_url = ""

        container = ttk.Frame(self, padding=18, style="Card.TFrame")
        container.pack(fill="both", expand=True)

        ttk.Label(
            container,
            text="请使用手机网易云音乐 App 扫码登录",
            style="CardTitle.TLabel",
        ).pack(pady=(0, 10))

        self.canvas = tk.Canvas(
            container,
            width=280,
            height=280,
            bg="#FFFFFF",
            highlightthickness=1,
            highlightbackground=BORDER_COLOR,
        )
        self.canvas.pack(pady=(0, 10))

        self.status_var = tk.StringVar(value="正在获取登录二维码...")
        ttk.Label(container, textvariable=self.status_var, style="CardSub.TLabel", wraplength=280).pack(pady=(0, 8))

        self.url_var = tk.StringVar(value="")
        url_entry = ttk.Entry(container, textvariable=self.url_var, width=40, state="readonly")
        url_entry.pack(pady=(0, 10))

        btn_row = ttk.Frame(container, style="Card.TFrame")
        btn_row.pack(fill="x")
        self.refresh_btn = ttk.Button(btn_row, text="刷新二维码", command=self._start_login_flow)
        self.refresh_btn.pack(side="left", padx=(0, 6))
        self.open_btn = ttk.Button(btn_row, text="在浏览器打开", command=self._open_url, state="disabled")
        self.open_btn.pack(side="left", padx=(0, 6))
        self.copy_btn = ttk.Button(btn_row, text="复制链接", command=self._copy_url, state="disabled")
        self.copy_btn.pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="关闭", command=self._close).pack(side="right")

        cookie_row = ttk.Frame(container, style="Card.TFrame")
        cookie_row.pack(fill="x", pady=(8, 0))
        ttk.Button(
            cookie_row,
            text="扫码受限？点击前往官网获取 Cookie 导入",
            command=self._switch_to_cookie_import,
        ).pack(fill="x")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)
        self._start_login_flow()

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        dw = self.winfo_reqwidth()
        dh = self.winfo_reqheight()
        x = px + max((pw - dw) // 2, 0)
        y = py + max((ph - dh) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if self._closed.is_set():
            return
        try:
            self.after(0, fn)
        except tk.TclError:
            pass

    def _close(self) -> None:
        self._closed.set()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def _open_url(self) -> None:
        if self._login_url:
            webbrowser.open(self._login_url)

    def _copy_url(self) -> None:
        if self._login_url:
            _safe_copy(self, self._login_url, notice="登录链接已复制到剪贴板")

    def _switch_to_cookie_import(self) -> None:
        webbrowser.open("https://music.163.com/")
        cb = self.on_switch_cookie
        self._close()
        if cb is not None:
            cb()

    def _draw_qr_or_fallback(self, url: str) -> None:
        self.canvas.delete("all")
        try:
            matrix = encode_qr_matrix(url, border=4)
        except Exception as exc:
            self.canvas.create_text(
                140,
                125,
                text="二维码生成失败",
                fill=TEXT_PRIMARY,
                font=("Microsoft YaHei UI", 10, "bold"),
                justify="center",
            )
            self.canvas.create_text(
                140,
                160,
                text=f"{exc}\n可点击下方“在浏览器打开”登录",
                fill=TEXT_SECONDARY,
                font=("Microsoft YaHei UI", 9),
                justify="center",
                width=240,
            )
            return

        canvas_size = 280
        size = len(matrix)
        cell = max(1, canvas_size // size)
        offset = (canvas_size - cell * size) // 2
        for r, row in enumerate(matrix):
            for c, val in enumerate(row):
                if val:
                    x0 = offset + c * cell
                    y0 = offset + r * cell
                    self.canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell, fill="#000000", outline="")

    def _start_login_flow(self) -> None:
        self._closed.clear()
        self.refresh_btn.config(state="disabled")
        self.open_btn.config(state="disabled")
        self.copy_btn.config(state="disabled")
        self.status_var.set("正在获取登录二维码...")
        self.canvas.delete("all")
        self.canvas.create_text(120, 120, text="加载中...", fill=TEXT_SECONDARY, font=("Microsoft YaHei UI", 10))
        self._client = NeteasePartnerClient(api_config=self.cfg.api)

        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        try:
            unikey = self._client.create_qr_key()
        except (ApiRequestError, RiskControlError) as exc:
            self._dispatch(lambda err=str(exc): self._on_error(f"获取二维码失败：{err}"))
            return

        login_url = f"https://music.163.com/login?codekey={unikey}"

        def _show_qr() -> None:
            self._login_url = login_url
            self.url_var.set(login_url)
            self.open_btn.config(state="normal")
            self.copy_btn.config(state="normal")
            self.refresh_btn.config(state="normal")
            self._draw_qr_or_fallback(login_url)
            self.status_var.set("等待扫码中...")

        self._dispatch(_show_qr)

        while not self._closed.is_set():
            if self._closed.wait(2.0):
                return
            try:
                status = self._client.poll_qr_status(unikey)
            except RiskControlError as exc:
                self._dispatch(
                    lambda err=str(exc): self._on_error(
                        f"{err}\n如仍被拦截，请点击下方“前往官网获取 Cookie 导入”。"
                    )
                )
                return
            except ApiRequestError as exc:
                self._dispatch(lambda err=str(exc): self.status_var.set(f"网络波动，继续重试：{err}"))
                continue

            if status.code == 801:
                self._dispatch(lambda: self.status_var.set("等待扫码中..."))
            elif status.code == 802:
                self._dispatch(lambda: self.status_var.set("已扫码，请在手机上点击确认登录..."))
            elif status.code == 800:
                self._dispatch(lambda: self._on_error("二维码已过期，请点击“刷新二维码”重试。"))
                return
            elif status.code == 803:
                if not status.music_u:
                    self._dispatch(lambda: self._on_error("扫码已确认，但未获取到 MUSIC_U Cookie。"))
                    return
                save_cookies(self.cfg.config_path, status.music_u, status.csrf)
                account: AccountInfo | None = None
                try:
                    account = self._client.get_account_info()
                except Exception:
                    pass
                self._dispatch(lambda u=status.music_u, c=status.csrf, acc=account: self._finish(u, c, acc))
                return

    def _on_error(self, message: str) -> None:
        if self._closed.is_set():
            return
        self.status_var.set(message)
        self.refresh_btn.config(state="normal")

    def _finish(self, music_u: str, csrf: str, account: AccountInfo | None) -> None:
        if self._closed.is_set():
            return
        self.on_success(music_u, csrf, account)
        self._close()


class CookieLoginDialog(tk.Toplevel):
    """Cookie-first login dialog supporting one-click browser extraction and clipboard smart import."""

    def __init__(
        self,
        parent: tk.Misc,
        cfg: AppConfig,
        on_success: Callable[[str, str, AccountInfo | None], None],
        on_open_settings: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("一键提取 Cookie 登录")
        self.configure(bg=BG_CARD)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self.cfg = cfg
        self.on_success = on_success
        self.on_open_settings = on_open_settings
        self._closed = threading.Event()
        self._stop_event: threading.Event | None = None
        self._browsers: list[BrowserCandidate] = find_chromium_browsers()

        container = ttk.Frame(self, padding=18, style="Card.TFrame")
        container.pack(fill="both", expand=True)

        ttk.Label(container, text="网易云音乐 Cookie 一键登录", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text="绕过模拟扫码风控（8821），通过独立临时浏览器或剪贴板直接提取登录凭证。",
            style="CardSub.TLabel",
            wraplength=440,
        ).pack(anchor="w", pady=(3, 12))

        # Section 1: One-click browser extraction
        browser_group = ttk.LabelFrame(
            container,
            text="方式一（推荐）：打开浏览器登录后自动提取",
            style="Card.TLabelframe",
            padding=12,
        )
        browser_group.pack(fill="x", pady=(0, 10))

        row_sel = ttk.Frame(browser_group, style="Card.TFrame")
        row_sel.pack(fill="x", pady=(0, 8))
        ttk.Label(row_sel, text="选择浏览器:", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        self.browser_var = tk.StringVar()
        browser_names = [b.name for b in self._browsers]
        self.browser_combo = ttk.Combobox(
            row_sel,
            textvariable=self.browser_var,
            values=browser_names,
            state="readonly" if browser_names else "disabled",
            width=26,
        )
        if browser_names:
            self.browser_var.set(browser_names[0])
        else:
            self.browser_var.set("未检测到 Edge / Chrome")
        self.browser_combo.pack(side="left", fill="x", expand=True)

        btn_row = ttk.Frame(browser_group, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(0, 8))
        self.launch_btn = ttk.Button(
            btn_row,
            text="打开官网登录并自动提取",
            command=self._start_browser_extract,
            style="Accent.TButton",
            state="normal" if self._browsers else "disabled",
        )
        self.launch_btn.pack(side="left", padx=(0, 8))
        self.cancel_btn = ttk.Button(
            btn_row,
            text="取消并关闭浏览器",
            command=self._cancel_browser_extract,
            state="disabled",
        )
        self.cancel_btn.pack(side="left")

        self.status_var = tk.StringVar(
            value=(
                "1. 点击上方按钮打开独立网易云网页\n"
                "2. 在网页内使用扫码/手机号正常登录\n"
                "3. 登录完成后自动提取 Cookie 并关闭该窗口"
                if self._browsers
                else "未检测到 Microsoft Edge 或 Google Chrome，请使用下方“剪贴板一键识别”。"
            )
        )
        ttk.Label(browser_group, textvariable=self.status_var, style="CardSub.TLabel", wraplength=420).pack(anchor="w")

        # Section 2: Clipboard smart import
        clip_group = ttk.LabelFrame(
            container,
            text="方式二：从剪贴板一键识别导入",
            style="Card.TLabelframe",
            padding=12,
        )
        clip_group.pack(fill="x", pady=(0, 12))
        ttk.Label(
            clip_group,
            text="自动识别完整 Cookie 请求头、F12 复制的 cURL / fetch、Cookie-Editor JSON 或纯 MUSIC_U。",
            style="CardSub.TLabel",
            wraplength=420,
        ).pack(anchor="w", pady=(0, 8))
        self.clip_btn = ttk.Button(
            clip_group,
            text="从剪贴板一键识别并保存",
            command=self._import_from_clipboard,
        )
        self.clip_btn.pack(anchor="w")

        # Footer
        footer = ttk.Frame(container, style="Card.TFrame")
        footer.pack(fill="x")
        ttk.Button(footer, text="前往手动配置页", command=self._open_settings).pack(side="left")
        ttk.Button(footer, text="关闭", command=self._close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        dw = self.winfo_reqwidth()
        dh = self.winfo_reqheight()
        x = px + max((pw - dw) // 2, 0)
        y = py + max((ph - dh) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if self._closed.is_set():
            return
        try:
            self.after(0, fn)
        except tk.TclError:
            pass

    def _set_busy(self, busy: bool) -> None:
        self.launch_btn.config(state="disabled" if (busy or not self._browsers) else "normal")
        self.cancel_btn.config(state="normal" if busy else "disabled")
        self.clip_btn.config(state="disabled" if busy else "normal")
        self.browser_combo.config(state="disabled" if (busy or not self._browsers) else "readonly")

    def _selected_browser(self) -> BrowserCandidate | None:
        name = self.browser_var.get()
        for cand in self._browsers:
            if cand.name == name:
                return cand
        return self._browsers[0] if self._browsers else None

    def _start_browser_extract(self) -> None:
        browser = self._selected_browser()
        if browser is None:
            messagebox.showwarning("提示", "未检测到可用的 Edge 或 Chrome 浏览器。", parent=self)
            return
        self._stop_event = threading.Event()
        stop_ev = self._stop_event
        self._set_busy(True)

        def _worker() -> None:
            try:
                extracted = extract_cookie_via_browser(
                    browser=browser,
                    stop_event=stop_ev,
                    on_status=lambda msg: self._dispatch(lambda m=msg: self.status_var.set(m)),
                )
            except CookieExtractCancelled as exc:
                self._dispatch(lambda e=str(exc): (self.status_var.set(e), self._set_busy(False)))
                return
            except CookieExtractError as exc:
                self._dispatch(lambda e=str(exc): (self.status_var.set(f"提取失败：{e}"), self._set_busy(False)))
                return
            self._verify_and_save(extracted.music_u, extracted.csrf)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_browser_extract(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
            self.status_var.set("正在关闭登录浏览器...")
            self.cancel_btn.config(state="disabled")

    def _import_from_clipboard(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            messagebox.showwarning("剪贴板为空", "未读取到文本内容，请先复制 Cookie 后再试。", parent=self)
            return
        music_u, csrf = extract_cookies_from_text(text)
        if not music_u:
            messagebox.showwarning(
                "未识别到 MUSIC_U",
                "剪贴板内容中未找到有效的 MUSIC_U 字段。\n支持完整 Cookie、cURL / fetch、JSON 或纯 MUSIC_U。",
                parent=self,
            )
            return
        self._set_busy(True)
        self.status_var.set("正在校验剪贴板中的 Cookie...")
        threading.Thread(target=self._verify_and_save, args=(music_u, csrf), daemon=True).start()

    def _verify_and_save(self, music_u: str, csrf: str) -> None:
        save_cookies(self.cfg.config_path, music_u, csrf)
        account: AccountInfo | None = None
        verify_err = ""
        client = NeteasePartnerClient(api_config=self.cfg.api, music_u=music_u, csrf=csrf)
        try:
            account = client.get_account_info()
        except (AuthExpiredError, RiskControlError, ApiRequestError) as exc:
            verify_err = str(exc)

        def _finish() -> None:
            if verify_err and account is None:
                logger.warning("已提取并保存 Cookie，但校验账号失败: %s", verify_err)
            self.on_success(music_u, csrf, account)
            self._close()

        self._dispatch(_finish)

    def _open_settings(self) -> None:
        cb = self.on_open_settings
        self._close()
        if cb is not None:
            cb()

    def _close(self) -> None:
        self._closed.set()
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class NcmpGuiApp:
    """Main desktop application window for NetEase Music Partner automation."""

    def __init__(
        self,
        root: tk.Tk,
        config_path: str | Path | None = None,
        debug: bool = False,
        *,
        auto_run: bool = False,
        auto_close: bool = False,
        startup_delay_sec: int = 0,
    ) -> None:
        self.root = root
        self.debug = debug
        self.auto_run = bool(auto_run)
        self.auto_close_default = bool(auto_close)
        self.startup_delay_sec = max(0, int(startup_delay_sec))
        self.cfg = load_config(config_path)
        self.store = ProgressStore(self.cfg.storage.data_dir)

        self._destroyed = False
        self._running = False
        self._stop_event: threading.Event | None = None
        self._log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._after_id: str | None = None
        self._autorun_after_id: str | None = None
        self._autoclose_after_id: str | None = None
        self._autorun_pending = False
        self._last_markdown = ""
        self._last_inspect_json = ""
        self._show_music_u = False
        self._show_csrf = False

        self._setup_logging()
        self._configure_styles()
        self._build_ui()
        self._load_config_into_form()
        self._refresh_stats_view()
        self._poll_log_queue()
        self._sched_after_id: str | None = self.root.after(
            200, lambda: self._refresh_schedule_async(silent=True) if not self._destroyed else None
        )
        self._bind_settings_mousewheel()
        if self.auto_run:
            self._autorun_after_id = self.root.after(
                300, lambda: self._begin_auto_run(self.startup_delay_sec) if not self._destroyed else None
            )

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _setup_logging(self) -> None:
        root_logger = setup_logging(self.cfg.logging, debug=self.debug)
        # Remove any stale QueueLogHandler before adding a fresh one
        for handler in list(root_logger.handlers):
            if isinstance(handler, QueueLogHandler):
                root_logger.removeHandler(handler)
        self._queue_handler = QueueLogHandler(self._log_queue)
        root_logger.addHandler(self._queue_handler)

    def _configure_styles(self) -> None:
        self.root.title(f"ncmp-auto · 网易云音乐合伙人自动评分 v{__version__}")
        self.root.geometry("980x700")
        self.root.minsize(840, 620)
        self.root.configure(bg=BG_APP)

        style = ttk.Style(self.root)
        available = set(style.theme_names())
        if "vista" in available:
            style.theme_use("vista")
        elif "clam" in available:
            style.theme_use("clam")

        base_font = ("Microsoft YaHei UI", 9)
        style.configure(".", font=base_font, background=BG_APP, foreground=TEXT_PRIMARY)
        style.configure("App.TFrame", background=BG_APP)
        style.configure("Header.TFrame", background=BG_CARD)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Card.TLabelframe", background=BG_CARD, borderwidth=1, relief="solid")
        style.configure("Card.TLabelframe.Label", background=BG_CARD, foreground=TEXT_PRIMARY, font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Title.TLabel", background=BG_CARD, foreground=ACCENT_RED, font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Subtitle.TLabel", background=BG_CARD, foreground=TEXT_SECONDARY, font=("Microsoft YaHei UI", 9))
        style.configure("CardTitle.TLabel", background=BG_CARD, foreground=TEXT_PRIMARY, font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("CardSub.TLabel", background=BG_CARD, foreground=TEXT_SECONDARY, font=("Microsoft YaHei UI", 9))
        style.configure("MetricLabel.TLabel", background=BG_CARD, foreground=TEXT_SECONDARY, font=("Microsoft YaHei UI", 9))
        style.configure("MetricValue.TLabel", background=BG_CARD, foreground=TEXT_PRIMARY, font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("MetricAccent.TLabel", background=BG_CARD, foreground=ACCENT_RED, font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Card.TCheckbutton", background=BG_CARD, foreground=TEXT_PRIMARY)
        style.configure("App.TCheckbutton", background=BG_APP, foreground=TEXT_PRIMARY)
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 9, "bold"), padding=(12, 5))
        style.configure("TNotebook", background=BG_APP, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 7), font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Treeview", rowheight=26, font=("Microsoft YaHei UI", 9))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _build_ui(self) -> None:
        # Top Header Bar
        header_border = tk.Frame(self.root, bg=BORDER_COLOR, height=1)
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(18, 12))
        header.pack(fill="x")
        header_border.pack(fill="x")

        title_box = ttk.Frame(header, style="Header.TFrame")
        title_box.pack(side="left", fill="y")
        ttk.Label(title_box, text="ncmp-auto · 音乐合伙人自动评分", style="Title.TLabel").pack(anchor="w")

        self.account_var = tk.StringVar(value=self._format_account_badge(None))
        ttk.Label(title_box, textvariable=self.account_var, style="Subtitle.TLabel").pack(anchor="w", pady=(2, 0))

        header_actions = ttk.Frame(header, style="Header.TFrame")
        header_actions.pack(side="right", fill="y")
        self.qr_btn = ttk.Button(header_actions, text="一键提取 Cookie", command=self._open_cookie_login, style="Accent.TButton")
        self.qr_btn.pack(side="left", padx=(0, 8), pady=6)
        self.status_btn = ttk.Button(header_actions, text="检查状态", command=self._check_status_async)
        self.status_btn.pack(side="left", padx=(0, 8), pady=6)
        self.refresh_btn = ttk.Button(header_actions, text="刷新 Cookie", command=self._refresh_cookie_async)
        self.refresh_btn.pack(side="left", pady=6)

        # Notebook
        body = ttk.Frame(self.root, style="App.TFrame", padding=(14, 10, 14, 12))
        body.pack(fill="both", expand=True)

        self.notebook = ttk.Notebook(body)
        self.notebook.pack(fill="both", expand=True)

        self.tab_dashboard = ttk.Frame(self.notebook, style="App.TFrame", padding=12)
        self.tab_settings = ttk.Frame(self.notebook, style="App.TFrame", padding=12)
        self.tab_schedule = ttk.Frame(self.notebook, style="App.TFrame", padding=12)
        self.tab_stats = ttk.Frame(self.notebook, style="App.TFrame", padding=12)
        self.tab_inspect = ttk.Frame(self.notebook, style="App.TFrame", padding=12)

        self.notebook.add(self.tab_dashboard, text="  任务控制台  ")
        self.notebook.add(self.tab_settings, text="  账号与策略配置  ")
        self.notebook.add(self.tab_schedule, text="  开机与定时运行  ")
        self.notebook.add(self.tab_stats, text="  周报与历史记录  ")
        self.notebook.add(self.tab_inspect, text="  接口排障  ")

        self._build_dashboard_tab()
        self._build_settings_tab()
        self._build_schedule_tab()
        self._build_stats_tab()
        self._build_inspect_tab()

    def _build_card(self, parent: ttk.Frame, label: str, var: tk.StringVar, accent: bool = False) -> ttk.Frame:
        outer = tk.Frame(parent, bg=BORDER_COLOR, bd=0)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=(14, 10))
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        ttk.Label(inner, text=label, style="MetricLabel.TLabel").pack(anchor="w")
        ttk.Label(
            inner,
            textvariable=var,
            style="MetricAccent.TLabel" if accent else "MetricValue.TLabel",
        ).pack(anchor="w", pady=(4, 0))
        return outer  # type: ignore[return-value]

    def _build_dashboard_tab(self) -> None:
        # 4 summary cards
        cards_row = ttk.Frame(self.tab_dashboard, style="App.TFrame")
        cards_row.pack(fill="x", pady=(0, 12))
        for col in range(4):
            cards_row.columnconfigure(col, weight=1, uniform="metric")

        self.card_base_var = tk.StringVar(value="待检查")
        self.card_local_var = tk.StringVar(value="0 / 0")
        self.card_weekly_var = tk.StringVar(value="未知")
        self.card_state_var = tk.StringVar(value="空闲")

        self._build_card(cards_row, "今日基础任务", self.card_base_var).grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self._build_card(cards_row, "今日本地提交 (基础/额外)", self.card_local_var).grid(row=0, column=1, sticky="nsew", padx=(0, 8))
        self._build_card(cards_row, "接口本周积分", self.card_weekly_var, accent=True).grid(row=0, column=2, sticky="nsew", padx=(0, 8))
        self._build_card(cards_row, "当前运行状态", self.card_state_var).grid(row=0, column=3, sticky="nsew")

        # Control bar card
        ctrl_outer = tk.Frame(self.tab_dashboard, bg=BORDER_COLOR)
        ctrl_outer.pack(fill="x", pady=(0, 12))
        ctrl = ttk.Frame(ctrl_outer, style="Card.TFrame", padding=(14, 10))
        ctrl.pack(fill="x", padx=1, pady=1)

        self.quick_dry_run = tk.BooleanVar(value=self.cfg.strategy.dry_run)
        self.quick_extra = tk.BooleanVar(value=self.cfg.strategy.enable_extra)
        self.quick_refresh = tk.BooleanVar(value=self.cfg.auth.auto_refresh)
        self.quick_auto_close = tk.BooleanVar(value=self.auto_close_default)

        ttk.Checkbutton(ctrl, text="演练模式", variable=self.quick_dry_run, style="Card.TCheckbutton").pack(side="left", padx=(0, 10))
        ttk.Checkbutton(ctrl, text="额外评定", variable=self.quick_extra, style="Card.TCheckbutton").pack(side="left", padx=(0, 10))
        ttk.Checkbutton(ctrl, text="自动续期", variable=self.quick_refresh, style="Card.TCheckbutton").pack(side="left", padx=(0, 10))
        ttk.Checkbutton(ctrl, text="完成后自动关闭", variable=self.quick_auto_close, style="Card.TCheckbutton").pack(side="left", padx=(0, 10))

        self.clear_log_btn = ttk.Button(ctrl, text="清空日志", command=self._clear_log)
        self.clear_log_btn.pack(side="right", padx=(6, 0))
        self.stop_btn = ttk.Button(ctrl, text="停止任务", command=self._stop_run, state="disabled")
        self.stop_btn.pack(side="right", padx=(6, 0))
        self.start_btn = ttk.Button(ctrl, text="开始自动评分", command=self._start_run_async, style="Accent.TButton")
        self.start_btn.pack(side="right")

        # Real-time log panel
        log_frame = ttk.LabelFrame(self.tab_dashboard, text="实时运行日志 (UTC+8)", style="Card.TLabelframe", padding=8)
        log_frame.pack(fill="both", expand=True)

        self.log_text = ScrolledText(
            log_frame,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            bg="#FFFFFF",
            fg=TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
        )
        self.log_text.pack(fill="both", expand=True)
        self.log_text.tag_configure("INFO", foreground=COLOR_INFO)
        self.log_text.tag_configure("WARNING", foreground=COLOR_WARN)
        self.log_text.tag_configure("ERROR", foreground=COLOR_ERR)
        self.log_text.tag_configure("CRITICAL", foreground=COLOR_ERR)
        self.log_text.tag_configure("DEBUG", foreground=COLOR_DEBUG)

    def _build_settings_tab(self) -> None:
        # Scrollable container for settings cards; keep the save bar pinned at the bottom.
        scroll_container = ttk.Frame(self.tab_settings, style="App.TFrame")
        scroll_container.pack(fill="both", expand=True)

        self.settings_canvas = tk.Canvas(
            scroll_container,
            bg=BG_APP,
            highlightthickness=0,
            borderwidth=0,
            yscrollincrement=20,
        )
        self.settings_vscroll = ttk.Scrollbar(
            scroll_container,
            orient="vertical",
            command=self.settings_canvas.yview,
        )
        self.settings_canvas.configure(yscrollcommand=self.settings_vscroll.set)
        self.settings_canvas.pack(side="left", fill="both", expand=True)
        self.settings_vscroll.pack(side="right", fill="y", padx=(6, 0))

        self.settings_inner = ttk.Frame(self.settings_canvas, style="App.TFrame", padding=(0, 0, 2, 4))
        self._settings_canvas_window = self.settings_canvas.create_window(
            (0, 0),
            window=self.settings_inner,
            anchor="nw",
        )
        self.settings_inner.bind("<Configure>", self._sync_settings_scrollregion)
        self.settings_canvas.bind("<Configure>", self._sync_settings_canvas_width)

        # Auth card
        auth_group = ttk.LabelFrame(self.settings_inner, text="账号凭证", style="Card.TLabelframe", padding=12)
        auth_group.pack(fill="x", pady=(0, 12))
        auth_group.columnconfigure(1, weight=1)

        self.var_music_u = tk.StringVar()
        self.var_csrf = tk.StringVar()
        self.var_raw_cookie = tk.StringVar()
        self.var_auto_refresh = tk.BooleanVar(value=False)

        ttk.Label(auth_group, text="MUSIC_U:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
        self.entry_music_u = ttk.Entry(auth_group, textvariable=self.var_music_u, show="*")
        self.entry_music_u.grid(row=0, column=1, sticky="ew", pady=4)
        self.btn_toggle_u = ttk.Button(auth_group, text="显示", width=6, command=self._toggle_music_u)
        self.btn_toggle_u.grid(row=0, column=2, padx=(6, 0), pady=4)

        ttk.Label(auth_group, text="__csrf:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        self.entry_csrf = ttk.Entry(auth_group, textvariable=self.var_csrf, show="*")
        self.entry_csrf.grid(row=1, column=1, sticky="ew", pady=4)
        self.btn_toggle_csrf = ttk.Button(auth_group, text="显示", width=6, command=self._toggle_csrf)
        self.btn_toggle_csrf.grid(row=1, column=2, padx=(6, 0), pady=4)

        ttk.Label(auth_group, text="粘贴完整 Cookie:", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(auth_group, textvariable=self.var_raw_cookie).grid(row=2, column=1, sticky="ew", pady=4)
        cookie_btns = ttk.Frame(auth_group, style="Card.TFrame")
        cookie_btns.grid(row=2, column=2, padx=(6, 0), pady=4)
        ttk.Button(cookie_btns, text="解析 Cookie", command=self._parse_cookie_action).pack(side="left", padx=(0, 4))
        ttk.Button(cookie_btns, text="从剪贴板填入", command=self._fill_cookie_from_clipboard).pack(side="left")

        hint_row = ttk.Frame(auth_group, style="Card.TFrame")
        hint_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(2, 4))
        ttk.Label(
            hint_row,
            text="支持完整 Cookie、F12 复制的 cURL / fetch、Cookie-Editor JSON 或纯 MUSIC_U；也可直接点右侧一键提取。",
            style="CardSub.TLabel",
            wraplength=660,
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            hint_row,
            text="一键浏览器提取",
            command=self._open_cookie_login,
        ).pack(side="right", padx=(8, 0))
        ttk.Button(
            hint_row,
            text="打开网易云官网",
            command=lambda: webbrowser.open("https://music.163.com/"),
        ).pack(side="right", padx=(8, 0))

        ttk.Checkbutton(
            auth_group,
            text="每次执行任务前自动尝试续期登录态 (auto_refresh)",
            variable=self.var_auto_refresh,
            style="Card.TCheckbutton",
        ).grid(row=4, column=1, sticky="w", pady=(6, 0))

        # Strategy card
        strat_group = ttk.LabelFrame(self.settings_inner, text="评分与风控策略", style="Card.TLabelframe", padding=12)
        strat_group.pack(fill="x", pady=(0, 4))
        strat_group.columnconfigure(1, weight=1)
        strat_group.columnconfigure(3, weight=1)

        self.var_enable_extra = tk.BooleanVar(value=True)
        self.var_base_limit = tk.IntVar(value=5)
        self.var_extra_limit = tk.IntVar(value=15)
        self.var_score_min = tk.IntVar(value=3)
        self.var_score_max = tk.IntVar(value=5)
        self.var_score_weights = tk.StringVar(value="0.25, 0.5, 0.25")
        self.var_delay_min = tk.StringVar(value="20")
        self.var_delay_max = tk.StringVar(value="38")
        self.var_first_delay = tk.BooleanVar(value=True)
        self.var_shuffle_works = tk.BooleanVar(value=True)
        self.var_long_pause_prob = tk.StringVar(value="0.2")
        self.var_max_streak = tk.IntVar(value=3)
        self.var_cooldown_hours = tk.StringVar(value="12")
        self.var_comment = tk.StringVar(value="")
        self.var_sync_circle = tk.BooleanVar(value=False)

        ttk.Checkbutton(strat_group, text="自动完成额外评定任务 (enable_extra)", variable=self.var_enable_extra, style="Card.TCheckbutton").grid(row=0, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Checkbutton(strat_group, text="同步到云圈 (sync_yun_circle)", variable=self.var_sync_circle, style="Card.TCheckbutton").grid(row=0, column=2, columnspan=2, sticky="w", pady=3)

        ttk.Label(strat_group, text="基础任务每日上限:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Spinbox(strat_group, from_=0, to=50, textvariable=self.var_base_limit, width=10).grid(row=1, column=1, sticky="w", pady=3)
        ttk.Label(strat_group, text="额外评定每日上限:", style="CardSub.TLabel").grid(row=1, column=2, sticky="w", pady=3, padx=(12, 8))
        ttk.Spinbox(strat_group, from_=0, to=100, textvariable=self.var_extra_limit, width=10).grid(row=1, column=3, sticky="w", pady=3)

        ttk.Label(strat_group, text="最低评分 (1~5):", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Spinbox(strat_group, from_=1, to=5, textvariable=self.var_score_min, width=10).grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(strat_group, text="最高评分 (1~5):", style="CardSub.TLabel").grid(row=2, column=2, sticky="w", pady=3, padx=(12, 8))
        ttk.Spinbox(strat_group, from_=1, to=5, textvariable=self.var_score_max, width=10).grid(row=2, column=3, sticky="w", pady=3)

        ttk.Label(strat_group, text="评分权重 (逗号分隔，可留空):", style="CardSub.TLabel").grid(row=3, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Entry(strat_group, textvariable=self.var_score_weights).grid(row=3, column=1, columnspan=3, sticky="ew", pady=3)

        ttk.Label(strat_group, text="最小延时 (秒):", style="CardSub.TLabel").grid(row=4, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Entry(strat_group, textvariable=self.var_delay_min, width=12).grid(row=4, column=1, sticky="w", pady=3)
        ttk.Label(strat_group, text="最大延时 (秒):", style="CardSub.TLabel").grid(row=4, column=2, sticky="w", pady=3, padx=(12, 8))
        ttk.Entry(strat_group, textvariable=self.var_delay_max, width=12).grid(row=4, column=3, sticky="w", pady=3)

        ttk.Checkbutton(strat_group, text="首首歌前也模拟听歌等待", variable=self.var_first_delay, style="Card.TCheckbutton").grid(row=5, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Checkbutton(strat_group, text="随机打乱待评歌曲顺序", variable=self.var_shuffle_works, style="Card.TCheckbutton").grid(row=5, column=2, columnspan=2, sticky="w", pady=3)

        ttk.Label(strat_group, text="随机长停顿概率 (0~1):", style="CardSub.TLabel").grid(row=6, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Entry(strat_group, textvariable=self.var_long_pause_prob, width=12).grid(row=6, column=1, sticky="w", pady=3)
        ttk.Label(strat_group, text="防连号同分上限 (0=关闭):", style="CardSub.TLabel").grid(row=6, column=2, sticky="w", pady=3, padx=(12, 8))
        ttk.Spinbox(strat_group, from_=0, to=10, textvariable=self.var_max_streak, width=10).grid(row=6, column=3, sticky="w", pady=3)

        ttk.Label(strat_group, text="风控冷却保护 (小时):", style="CardSub.TLabel").grid(row=7, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Entry(strat_group, textvariable=self.var_cooldown_hours, width=12).grid(row=7, column=1, sticky="w", pady=3)

        ttk.Label(strat_group, text="评定评论 (留空不评论):", style="CardSub.TLabel").grid(row=8, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Entry(strat_group, textvariable=self.var_comment).grid(row=8, column=1, columnspan=3, sticky="ew", pady=3)

        # Save bar (pinned at bottom)
        btn_bar = ttk.Frame(self.tab_settings, style="App.TFrame")
        btn_bar.pack(fill="x", pady=(10, 0))
        self.cfg_path_var = tk.StringVar(value=f"配置文件: {self.cfg.config_path}")
        ttk.Label(btn_bar, textvariable=self.cfg_path_var, foreground=TEXT_SECONDARY).pack(side="left")

        ttk.Button(btn_bar, text="打开配置目录", command=lambda: _open_directory(self.cfg.config_path.parent)).pack(side="right", padx=(6, 0))
        ttk.Button(btn_bar, text="重新加载", command=self._reload_config_action).pack(side="right", padx=(6, 0))
        ttk.Button(btn_bar, text="保存配置", command=self._save_settings_action, style="Accent.TButton").pack(side="right")

    def _build_stats_tab(self) -> None:
        top = ttk.Frame(self.tab_stats, style="App.TFrame")
        top.pack(fill="x", pady=(0, 10))

        ttk.Label(top, text="选择周次:").pack(side="left", padx=(0, 6))
        self.week_var = tk.StringVar(value=get_week_id())
        self.week_combo = ttk.Combobox(top, textvariable=self.week_var, width=14, state="readonly")
        self.week_combo.pack(side="left", padx=(0, 10))
        self.week_combo.bind("<<ComboboxSelected>>", lambda _: self._refresh_stats_view())

        ttk.Button(top, text="刷新统计", command=self._refresh_stats_view).pack(side="left", padx=(0, 6))
        ttk.Button(top, text="复制 Markdown 周报", command=self._copy_markdown_report).pack(side="left")
        ttk.Button(top, text="打开数据目录", command=lambda: _open_directory(Path(self.cfg.storage.data_dir))).pack(side="right")

        summary_group = ttk.LabelFrame(self.tab_stats, text="周报摘要", style="Card.TLabelframe", padding=8)
        summary_group.pack(fill="x", pady=(0, 10))
        self.stats_summary_text = tk.Text(
            summary_group,
            height=9,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            bg="#FFFFFF",
            fg=TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
        )
        self.stats_summary_text.pack(fill="x")

        hist_group = ttk.LabelFrame(self.tab_stats, text="评定历史记录（最新在前）", style="Card.TLabelframe", padding=8)
        hist_group.pack(fill="both", expand=True)

        columns = ("time", "kind", "song", "score", "interval", "result", "code", "mode")
        self.history_tree = ttk.Treeview(hist_group, columns=columns, show="headings", selectmode="browse")
        headings = {
            "time": ("时间 (UTC+8)", 145),
            "kind": ("类型", 60),
            "song": ("歌曲名称", 220),
            "score": ("评分", 55),
            "interval": ("间隔", 95),
            "result": ("结果", 60),
            "code": ("回执码", 65),
            "mode": ("模式", 60),
        }
        for col, (title, width) in headings.items():
            self.history_tree.heading(col, text=title)
            self.history_tree.column(col, width=width, anchor="w" if col in {"time", "song"} else "center")

        yscroll = ttk.Scrollbar(hist_group, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=yscroll.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

    def _build_schedule_tab(self) -> None:
        # Card 1: Logon autostart (HKCU Run registry, no admin needed)
        auto_group = ttk.LabelFrame(
            self.tab_schedule,
            text="开机自启动（Windows 登录自动运行 · 无需管理员权限）",
            style="Card.TLabelframe",
            padding=12,
        )
        auto_group.pack(fill="x", pady=(0, 10))
        auto_group.columnconfigure(1, weight=1)

        self.var_autostart_state = tk.StringVar(value="点击“刷新状态”查看")
        self.var_autostart_mode = tk.StringVar(value="gui")
        self.var_autostart_delay = tk.StringVar(value="25")

        ttk.Label(auto_group, text="当前状态:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=2, padx=(0, 10))
        ttk.Label(auto_group, textvariable=self.var_autostart_state, style="CardTitle.TLabel").grid(row=0, column=1, columnspan=3, sticky="w", pady=2)

        mode_row = ttk.Frame(auto_group, style="Card.TFrame")
        mode_row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(6, 4))
        ttk.Radiobutton(
            mode_row,
            text="打开窗口自动评分，完成后自动关闭",
            value="gui",
            variable=self.var_autostart_mode,
        ).pack(side="left", padx=(0, 18))
        ttk.Radiobutton(
            mode_row,
            text="纯后台静默运行，不弹窗口，完成后自动退出",
            value="silent",
            variable=self.var_autostart_mode,
        ).pack(side="left")

        delay_row = ttk.Frame(auto_group, style="Card.TFrame")
        delay_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(2, 8))
        ttk.Label(delay_row, text="开机等待联网 (秒):", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        ttk.Entry(delay_row, textvariable=self.var_autostart_delay, width=8).pack(side="left")
        ttk.Label(
            delay_row,
            text="（建议 20~40 秒等待 Wi-Fi 连接；异常/风控时窗口会保留提醒，不会自动关闭）",
            style="CardSub.TLabel",
        ).pack(side="left", padx=(8, 0))

        auto_btns = ttk.Frame(auto_group, style="Card.TFrame")
        auto_btns.grid(row=3, column=0, columnspan=4, sticky="ew")
        self.autostart_enable_btn = ttk.Button(
            auto_btns,
            text="一键开启 / 更新开机自启",
            command=self._enable_autostart_async,
            style="Accent.TButton",
        )
        self.autostart_enable_btn.pack(side="left", padx=(0, 8))
        self.autostart_disable_btn = ttk.Button(
            auto_btns,
            text="关闭开机自启",
            command=self._disable_autostart_async,
        )
        self.autostart_disable_btn.pack(side="left")

        # Card 2: Daily Task Scheduler
        cfg_group = ttk.LabelFrame(
            self.tab_schedule,
            text="每日定时运行（Windows 任务计划程序 · 无需管理员权限）",
            style="Card.TLabelframe",
            padding=12,
        )
        cfg_group.pack(fill="x", pady=(0, 10))
        cfg_group.columnconfigure(1, weight=1)
        cfg_group.columnconfigure(3, weight=1)

        self.var_sched_state = tk.StringVar(value="点击“刷新状态”查看")
        self.var_sched_next = tk.StringVar(value="-")
        self.var_sched_last = tk.StringVar(value="-")
        self.var_sched_exe = tk.StringVar(value=str(resolve_silent_python()))

        ttk.Label(cfg_group, text="任务状态:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=2, padx=(0, 8))
        ttk.Label(cfg_group, textvariable=self.var_sched_state, style="CardTitle.TLabel").grid(row=0, column=1, columnspan=3, sticky="w", pady=2)
        ttk.Label(cfg_group, text="下次运行:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=2, padx=(0, 8))
        ttk.Label(cfg_group, textvariable=self.var_sched_next, style="CardSub.TLabel").grid(row=1, column=1, sticky="w", pady=2)
        ttk.Label(cfg_group, text="上次运行:", style="CardSub.TLabel").grid(row=1, column=2, sticky="w", pady=2, padx=(12, 8))
        ttk.Label(cfg_group, textvariable=self.var_sched_last, style="CardSub.TLabel").grid(row=1, column=3, sticky="w", pady=2)

        self.var_sched_hour = tk.IntVar(value=9)
        self.var_sched_minute = tk.IntVar(value=30)
        self.var_sched_jitter = tk.StringVar(value="300")
        self.var_sched_catchup = tk.BooleanVar(value=True)

        time_row = ttk.Frame(cfg_group, style="Card.TFrame")
        time_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(8, 4))
        ttk.Label(time_row, text="每日时间:", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        ttk.Spinbox(time_row, from_=0, to=23, textvariable=self.var_sched_hour, width=5, format="%02.0f").pack(side="left")
        ttk.Label(time_row, text=" : ", style="CardTitle.TLabel").pack(side="left")
        ttk.Spinbox(time_row, from_=0, to=59, textvariable=self.var_sched_minute, width=5, format="%02.0f").pack(side="left")
        ttk.Label(time_row, text="  启动抖动 (秒):", style="CardSub.TLabel").pack(side="left", padx=(16, 8))
        ttk.Entry(time_row, textvariable=self.var_sched_jitter, width=8).pack(side="left")
        ttk.Label(time_row, text="（0~N 秒随机延迟）", style="CardSub.TLabel").pack(side="left", padx=(6, 0))

        ttk.Checkbutton(
            cfg_group,
            text="错过计划时间时开机自动补跑（推荐开启，仅联网时触发，用电池亦可运行）",
            variable=self.var_sched_catchup,
            style="Card.TCheckbutton",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 4))

        ttk.Label(
            cfg_group,
            text="后台静默执行程序: " + str(resolve_silent_python()),
            style="CardSub.TLabel",
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(2, 0))

        # Action bar
        act_bar = ttk.Frame(self.tab_schedule, style="App.TFrame")
        act_bar.pack(fill="x")
        self.sched_enable_btn = ttk.Button(
            act_bar,
            text="一键开启 / 更新每日定时",
            command=self._enable_schedule_async,
            style="Accent.TButton",
        )
        self.sched_enable_btn.pack(side="left", padx=(0, 8))
        self.sched_disable_btn = ttk.Button(act_bar, text="关闭定时运行", command=self._disable_schedule_async)
        self.sched_disable_btn.pack(side="left", padx=(0, 8))
        self.sched_refresh_btn = ttk.Button(act_bar, text="刷新状态", command=self._refresh_schedule_async)
        self.sched_refresh_btn.pack(side="left")

        ttk.Button(
            act_bar,
            text="打开系统任务计划程序",
            command=self._open_task_scheduler_ui,
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            act_bar,
            text="打开日志目录",
            command=lambda: _open_directory(Path(self.cfg.logging.log_dir)),
        ).pack(side="right")

    def _apply_autostart_status(self, st: AutostartStatus) -> None:
        if not st.enabled:
            self.var_autostart_state.set("未开启")
            return
        if st.mode == "silent":
            self.var_autostart_state.set(f"已开启（后台静默运行，等待 {st.delay_sec}s，完成后自动退出）")
        else:
            close_text = "完成后自动关闭" if st.auto_close else "完成后保留窗口"
            self.var_autostart_state.set(f"已开启（打开窗口自动评分，等待 {st.delay_sec}s，{close_text}）")
        self.var_autostart_mode.set(st.mode or "gui")
        self.var_autostart_delay.set(str(st.delay_sec))

    def _enable_autostart_async(self) -> None:
        mode = self.var_autostart_mode.get() or "gui"
        try:
            delay_sec = max(0, int(float(self.var_autostart_delay.get().strip() or "0")))
        except ValueError:
            messagebox.showerror("参数错误", "开机等待联网秒数必须为非负整数。", parent=self.root)
            return

        if not (self.var_music_u.get().strip() or self.cfg.auth.music_u):
            proceed = messagebox.askyesno(
                "尚未配置 Cookie",
                "检测到当前还没有保存 MUSIC_U 登录凭证。\n建议先点击右上角「一键提取 Cookie」完成登录。\n\n是否仍先开启开机自启动？",
                parent=self.root,
            )
            if not proceed:
                return

        self.autostart_enable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                cfg_arg = (
                    self.cfg.config_path
                    if self.cfg.config_path.resolve() != (default_project_dir() / "config" / "setting.yaml").resolve()
                    else None
                )
                st = enable_autostart(
                    mode=mode,
                    delay_sec=delay_sec,
                    auto_close=True,
                    config_path=cfg_arg,
                )
            except (SchedulerError, ValueError) as exc:
                self._dispatch(
                    lambda e=str(exc): (
                        self.autostart_enable_btn.config(state="normal"),
                        logger.error("开启开机自启动失败: %s", e),
                        messagebox.showerror("开启失败", e, parent=self.root),
                    )
                )
                return

            def _done() -> None:
                self.autostart_enable_btn.config(state="normal")
                self._apply_autostart_status(st)
                desc = "打开窗口自动评分并在完成后自动关闭" if mode == "gui" else "纯后台静默运行并在完成后自动退出"
                logger.info("已开启 Windows 开机自启动: %s (等待 %d 秒)", desc, delay_sec)
                messagebox.showinfo(
                    "开启成功",
                    f"已开启开机自启动！\n\n模式：{desc}\n开机等待联网：{delay_sec} 秒\n（可在 Windows 任务管理器 → 启动应用中随时查看）",
                    parent=self.root,
                )

            self._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _disable_autostart_async(self) -> None:
        self.autostart_disable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                removed = disable_autostart()
                st = query_autostart()
            except SchedulerError as exc:
                self._dispatch(
                    lambda e=str(exc): (
                        self.autostart_disable_btn.config(state="normal"),
                        logger.error("关闭开机自启动失败: %s", e),
                        messagebox.showerror("关闭失败", e, parent=self.root),
                    )
                )
                return

            def _done() -> None:
                self.autostart_disable_btn.config(state="normal")
                self._apply_autostart_status(st)
                if removed:
                    logger.info("已关闭 Windows 开机自启动")
                    messagebox.showinfo("已关闭", "已移除 Windows 开机自启动项。", parent=self.root)
                else:
                    messagebox.showinfo("提示", "当前并未开启开机自启动。", parent=self.root)

            self._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_schedule_status(self, st: ScheduleStatus) -> None:
        if not st.installed:
            self.var_sched_state.set(st.status_text or "未开启")
            self.var_sched_next.set("-")
            self.var_sched_last.set("-")
            self.var_sched_exe.set(str(resolve_silent_python()))
            return

        time_label = st.daily_time or f"{self.var_sched_hour.get():02d}:{self.var_sched_minute.get():02d}"
        state_desc = f"已开启（每日 {time_label} 自动静默运行 · {st.status_text}）" if st.enabled else f"已禁用（{st.status_text}）"
        self.var_sched_state.set(state_desc)
        self.var_sched_next.set(st.next_run or "-")
        last_parts = [p for p in (st.last_run, f"返回码 {st.last_result}" if st.last_result else "") if p]
        self.var_sched_last.set("  |  ".join(last_parts) if last_parts else "-")
        if st.command:
            self.var_sched_exe.set(st.command)
        if st.daily_time and ":" in st.daily_time:
            try:
                hh, mm = validate_daily_time(st.daily_time)
                self.var_sched_hour.set(hh)
                self.var_sched_minute.set(mm)
            except ValueError:
                pass
        self.var_sched_jitter.set(str(st.jitter_sec))
        self.var_sched_catchup.set(st.catch_up_missed)

    def _refresh_schedule_async(self, silent: bool = False) -> None:
        def _worker() -> None:
            try:
                auto_st = query_autostart()
            except Exception:
                auto_st = AutostartStatus(enabled=False)
            try:
                st = query_daily_task()
            except Exception as exc:
                if not silent:
                    self._dispatch(lambda e=str(exc): messagebox.showerror("查询失败", e, parent=self.root))
                return
            self._dispatch(lambda a=auto_st, s=st: (self._apply_autostart_status(a), self._apply_schedule_status(s)))

        threading.Thread(target=_worker, daemon=True).start()

    def _enable_schedule_async(self) -> None:
        try:
            hh = int(self.var_sched_hour.get())
            mm = int(self.var_sched_minute.get())
            daily_time = f"{hh:02d}:{mm:02d}"
            validate_daily_time(daily_time)
            jitter = max(0, int(float(self.var_sched_jitter.get().strip() or "0")))
        except ValueError as exc:
            messagebox.showerror("参数错误", f"请检查时间或抖动秒数：{exc}", parent=self.root)
            return

        if not (self.var_music_u.get().strip() or self.cfg.auth.music_u):
            proceed = messagebox.askyesno(
                "尚未配置 Cookie",
                "检测到当前还没有保存 MUSIC_U 登录凭证。\n建议先点击右上角「一键提取 Cookie」完成登录。\n\n是否仍先开启定时任务？",
                parent=self.root,
            )
            if not proceed:
                return

        catch_up = bool(self.var_sched_catchup.get())
        self.sched_enable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                # Pass config_path explicitly only when user runs with a non-default config file
                cfg_arg = self.cfg.config_path if self.cfg.config_path.resolve() != (default_project_dir() / "config" / "setting.yaml").resolve() else None
                st = install_daily_task(
                    daily_time=daily_time,
                    jitter_sec=jitter,
                    catch_up_missed=catch_up,
                    config_path=cfg_arg,
                )
            except SchedulerError as exc:
                self._dispatch(
                    lambda e=str(exc): (
                        self.sched_enable_btn.config(state="normal"),
                        logger.error("开启定时任务失败: %s", e),
                        messagebox.showerror("开启失败", e, parent=self.root),
                    )
                )
                return

            def _done() -> None:
                self.sched_enable_btn.config(state="normal")
                self._apply_schedule_status(st)
                logger.info("已开启 Windows 每日定时任务: 每天 %s (随机抖动 0~%d 秒, 错过补跑=%s)", daily_time, jitter, catch_up)
                messagebox.showinfo(
                    "开启成功",
                    f"已成功创建本地定时任务「{st.task_name}」！\n\n"
                    f"执行时间：每天 {daily_time}（+ 0~{jitter} 秒随机抖动）\n"
                    f"错过补跑：{'已开启' if catch_up else '未开启'}\n"
                    f"下次运行：{st.next_run or '请点击刷新查看'}",
                    parent=self.root,
                )

            self._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _disable_schedule_async(self) -> None:
        self.sched_disable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                removed = remove_daily_task()
                st = query_daily_task()
            except SchedulerError as exc:
                self._dispatch(
                    lambda e=str(exc): (
                        self.sched_disable_btn.config(state="normal"),
                        logger.error("关闭定时任务失败: %s", e),
                        messagebox.showerror("关闭失败", e, parent=self.root),
                    )
                )
                return

            def _done() -> None:
                self.sched_disable_btn.config(state="normal")
                self._apply_schedule_status(st)
                if removed:
                    logger.info("已关闭并删除 Windows 每日定时任务")
                    messagebox.showinfo("已关闭", "已移除本地每日定时自动运行任务。", parent=self.root)
                else:
                    messagebox.showinfo("提示", "当前并未开启定时自动运行任务。", parent=self.root)

            self._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_task_scheduler_ui(self) -> None:
        if sys.platform == "win32":
            subprocess.Popen(["mmc.exe", "taskschd.msc"])
        else:
            messagebox.showinfo("提示", "当前仅支持在 Windows 上打开任务计划程序。", parent=self.root)

    def _build_inspect_tab(self) -> None:
        top = ttk.Frame(self.tab_inspect, style="App.TFrame")
        top.pack(fill="x", pady=(0, 10))

        self.inspect_btn = ttk.Button(top, text="拉取每日任务原始 JSON", command=self._inspect_async, style="Accent.TButton")
        self.inspect_btn.pack(side="left", padx=(0, 8))
        ttk.Button(top, text="复制 JSON", command=self._copy_inspect_json).pack(side="left")
        ttk.Label(top, text="用于网易云接口字段变更时排障", foreground=TEXT_SECONDARY).pack(side="right")

        json_group = ttk.LabelFrame(self.tab_inspect, text="接口原始返回", style="Card.TLabelframe", padding=8)
        json_group.pack(fill="both", expand=True)

        self.inspect_text = ScrolledText(
            json_group,
            wrap="none",
            state="disabled",
            font=("Consolas", 9),
            bg="#FFFFFF",
            fg=TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
        )
        self.inspect_text.pack(fill="both", expand=True)

    # --- Helpers ---

    def _format_account_badge(self, account: AccountInfo | None) -> str:
        if account is not None:
            return f"已登录：{account.nickname} (userId={account.user_id})  |  MUSIC_U: {mask_secret(self.cfg.auth.music_u)}"
        if self.cfg.auth.music_u:
            return f"已配置 Cookie（MUSIC_U: {mask_secret(self.cfg.auth.music_u)}），点击“检查状态”验证"
        return "尚未配置登录凭证，请点击右侧“一键提取 Cookie”完成登录"

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if self._destroyed:
            return
        try:
            self.root.after(0, fn)
        except tk.TclError:
            pass

    def _poll_log_queue(self) -> None:
        if self._destroyed:
            return
        appended = False
        while True:
            try:
                level, message = self._log_queue.get_nowait()
            except queue.Empty:
                break
            if not appended:
                self.log_text.config(state="normal")
                appended = True
            self.log_text.insert("end", message + "\n", level)
        if appended:
            self.log_text.see("end")
            self.log_text.config(state="disabled")
        self._after_id = self.root.after(100, self._poll_log_queue)

    def _clear_log(self) -> None:
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    def _sync_settings_scrollregion(self, _event: tk.Event | None = None) -> None:
        if self._destroyed:
            return
        bbox = self.settings_canvas.bbox("all")
        if bbox is not None:
            self.settings_canvas.configure(scrollregion=bbox)

    def _sync_settings_canvas_width(self, event: tk.Event) -> None:
        if self._destroyed:
            return
        self.settings_canvas.itemconfigure(self._settings_canvas_window, width=event.width)

    def _bind_settings_mousewheel(self) -> None:
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_all(seq, self._on_settings_mousewheel, add="+")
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
        # Do not scroll empty space when all content already fits vertically.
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
                steps = int(delta / 120)
                if steps == 0:
                    steps = 1 if delta > 0 else -1
                units = -3 * steps
        else:
            return None

        self.settings_canvas.yview_scroll(units, "units")
        return "break"

    def _toggle_music_u(self) -> None:
        self._show_music_u = not self._show_music_u
        self.entry_music_u.config(show="" if self._show_music_u else "*")
        self.btn_toggle_u.config(text="隐藏" if self._show_music_u else "显示")

    def _toggle_csrf(self) -> None:
        self._show_csrf = not self._show_csrf
        self.entry_csrf.config(show="" if self._show_csrf else "*")
        self.btn_toggle_csrf.config(text="隐藏" if self._show_csrf else "显示")

    def _parse_cookie_action(self) -> None:
        raw = self.var_raw_cookie.get().strip()
        if not raw:
            messagebox.showwarning("提示", "请先粘贴 Cookie / cURL / fetch / JSON 内容", parent=self.root)
            return
        music_u, csrf = extract_cookies_from_text(raw)
        if not music_u and not csrf:
            messagebox.showwarning("解析失败", "未在输入中找到 MUSIC_U 或 __csrf 字段", parent=self.root)
            return
        if music_u:
            self.var_music_u.set(music_u)
        if csrf:
            self.var_csrf.set(csrf)
        messagebox.showinfo("解析成功", f"已提取 MUSIC_U={mask_secret(music_u)}, __csrf={mask_secret(csrf)}", parent=self.root)

    def _fill_cookie_from_clipboard(self) -> None:
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            messagebox.showwarning("剪贴板为空", "未读取到文本内容，请先复制后再试。", parent=self.root)
            return
        music_u, csrf = extract_cookies_from_text(text)
        if not music_u and not csrf:
            messagebox.showwarning("未识别到 Cookie", "剪贴板中未找到 MUSIC_U 或 __csrf。", parent=self.root)
            return
        self.var_raw_cookie.set("")
        if music_u:
            self.var_music_u.set(music_u)
        if csrf:
            self.var_csrf.set(csrf)
        messagebox.showinfo(
            "提取成功",
            f"已填入 MUSIC_U={mask_secret(music_u)}, __csrf={mask_secret(csrf)}\n请点击“保存配置”生效。",
            parent=self.root,
        )

    def _load_config_into_form(self) -> None:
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
        if strat.score_weights:
            self.var_score_weights.set(", ".join(f"{w:g}" for w in strat.score_weights))
        else:
            self.var_score_weights.set("")
        self.var_delay_min.set(f"{strat.delay_min_sec:g}")
        self.var_delay_max.set(f"{strat.delay_max_sec:g}")
        self.var_first_delay.set(strat.first_delay_enabled)
        self.var_shuffle_works.set(strat.shuffle_works)
        self.var_long_pause_prob.set(f"{strat.long_pause_prob:g}")
        self.var_max_streak.set(strat.max_consecutive_same_score)
        self.var_cooldown_hours.set(f"{strat.risk_cooldown_hours:g}")
        self.var_comment.set(strat.comment)
        self.var_sync_circle.set(strat.sync_yun_circle)

        self.quick_dry_run.set(strat.dry_run)
        self.quick_extra.set(strat.enable_extra)
        self.quick_refresh.set(self.cfg.auth.auto_refresh)
        self.account_var.set(self._format_account_badge(None))

    def _collect_and_validate_config(self) -> AppConfig:
        """Read form fields into self.cfg copy and validate strategy constraints."""
        self.cfg.auth.music_u = self.var_music_u.get().strip()
        self.cfg.auth.csrf = self.var_csrf.get().strip()
        self.cfg.auth.raw_cookie = self.var_raw_cookie.get().strip()
        self.cfg.auth.auto_refresh = bool(self.var_auto_refresh.get())

        weights_raw = self.var_score_weights.get().strip()
        weights: list[float] | None = None
        if weights_raw:
            weights = [float(part.strip()) for part in weights_raw.replace("，", ",").split(",") if part.strip()]

        self.cfg.strategy.enable_extra = bool(self.var_enable_extra.get())
        self.cfg.strategy.base_daily_limit = int(self.var_base_limit.get())
        self.cfg.strategy.extra_daily_limit = int(self.var_extra_limit.get())
        self.cfg.strategy.score_min = int(self.var_score_min.get())
        self.cfg.strategy.score_max = int(self.var_score_max.get())
        self.cfg.strategy.score_weights = weights
        self.cfg.strategy.delay_min_sec = float(self.var_delay_min.get().strip() or "0")
        self.cfg.strategy.delay_max_sec = float(self.var_delay_max.get().strip() or "0")
        self.cfg.strategy.first_delay_enabled = bool(self.var_first_delay.get())
        self.cfg.strategy.shuffle_works = bool(self.var_shuffle_works.get())
        self.cfg.strategy.long_pause_prob = float(self.var_long_pause_prob.get().strip() or "0")
        self.cfg.strategy.max_consecutive_same_score = int(self.var_max_streak.get())
        self.cfg.strategy.risk_cooldown_hours = max(0.0, float(self.var_cooldown_hours.get().strip() or "0"))
        self.cfg.strategy.comment = self.var_comment.get()
        self.cfg.strategy.sync_yun_circle = bool(self.var_sync_circle.get())

        # Validate strategy parameters eagerly
        RatingStrategy(self.cfg.strategy)
        return self.cfg

    def _save_settings_action(self) -> bool:
        try:
            cfg = self._collect_and_validate_config()
            save_app_config(cfg)
        except ValueError as exc:
            messagebox.showerror("配置校验失败", str(exc), parent=self.root)
            return False
        except Exception as exc:
            messagebox.showerror("保存失败", f"写入配置文件失败：{exc}", parent=self.root)
            return False

        self.quick_extra.set(cfg.strategy.enable_extra)
        self.quick_refresh.set(cfg.auth.auto_refresh)
        self.account_var.set(self._format_account_badge(None))
        logger.info("已保存配置到 %s", cfg.config_path)
        notice = f"配置已保存至：\n{cfg.config_path}"
        total_limit = cfg.strategy.base_daily_limit + cfg.strategy.extra_daily_limit
        if total_limit > 30:
            notice += (
                f"\n\n提示：当前每日总上限为 {total_limit} 首，建议控制在 20~25 首以内以降低风控概率。"
            )
        messagebox.showinfo("保存成功", notice, parent=self.root)
        return True

    def _reload_config_action(self) -> None:
        try:
            self.cfg = load_config(self.cfg.config_path)
            self.store = ProgressStore(self.cfg.storage.data_dir)
            self._load_config_into_form()
            self._refresh_stats_view()
            logger.info("已重新加载配置: %s", self.cfg.config_path)
        except Exception as exc:
            messagebox.showerror("加载失败", str(exc), parent=self.root)

    def _refresh_stats_view(self) -> None:
        records = self.store.load_records()
        current_week = get_week_id()
        weeks = sorted({current_week, *(r.week_id for r in records if r.week_id)}, reverse=True)
        self.week_combo["values"] = weeks
        selected = self.week_var.get()
        if selected not in weeks:
            selected = current_week
            self.week_var.set(selected)

        report = self.store.build_weekly_report(week_id=selected)
        plain = format_weekly_report(report, markdown=False)
        self._last_markdown = format_weekly_report(report, markdown=True)

        self.stats_summary_text.config(state="normal")
        self.stats_summary_text.delete("1.0", "end")
        self.stats_summary_text.insert("1.0", plain)
        self.stats_summary_text.config(state="disabled")

        for item in self.history_tree.get_children():
            self.history_tree.delete(item)

        today = now_cst().strftime("%Y-%m-%d")
        today_base = 0
        today_extra = 0
        interval_labels: list[str] = []
        prev_rec = None
        for rec in records:
            interval_labels.append(format_interval_label(rec, prev_rec))
            prev_rec = rec

        for rec, interval_label in zip(reversed(records), reversed(interval_labels)):
            if rec.week_id == selected:
                kind_label = "额外" if rec.task_kind == "extra" else "基础"
                result_label = "成功" if rec.success else "失败"
                mode_label = "演练" if rec.dry_run else "正式"
                self.history_tree.insert(
                    "",
                    "end",
                    values=(
                        rec.timestamp_cst,
                        kind_label,
                        rec.song_name,
                        rec.score,
                        interval_label,
                        result_label,
                        rec.receipt_code,
                        mode_label,
                    ),
                )
            if rec.date_cst == today and rec.success and not rec.dry_run:
                if rec.task_kind == "extra":
                    today_extra += 1
                else:
                    today_base += 1

        self.card_local_var.set(f"{today_base} / {today_extra}")

    def _copy_markdown_report(self) -> None:
        if not self._last_markdown:
            self._refresh_stats_view()
        _safe_copy(self.root, self._last_markdown, notice="Markdown 周报已复制到剪贴板")

    def _copy_inspect_json(self) -> None:
        if not self._last_inspect_json:
            messagebox.showinfo("提示", "请先点击“拉取每日任务原始 JSON”", parent=self.root)
            return
        _safe_copy(self.root, self._last_inspect_json, notice="原始 JSON 已复制到剪贴板")

    def _set_busy(self, running: bool, state_text: str) -> None:
        self._running = running
        self.card_state_var.set(state_text)
        self.start_btn.config(state="disabled" if running else "normal")
        self.stop_btn.config(state="normal" if running else "disabled")
        self.status_btn.config(state="disabled" if running else "normal")
        self.refresh_btn.config(state="disabled" if running else "normal")
        self.qr_btn.config(state="disabled" if running else "normal")
        self.inspect_btn.config(state="disabled" if running else "normal")

    def _build_client(self) -> NeteasePartnerClient:
        return NeteasePartnerClient(
            api_config=self.cfg.api,
            music_u=self.cfg.auth.music_u,
            csrf=self.cfg.auth.csrf,
        )

    def _open_cookie_login(self) -> None:
        if self._running:
            return
        CookieLoginDialog(
            self.root,
            self.cfg,
            on_success=self._on_cookie_login_success,
            on_open_settings=lambda: self.notebook.select(self.tab_settings),
        )

    def _on_cookie_login_success(self, music_u: str, csrf: str, account: AccountInfo | None) -> None:
        self.store.clear_risk_cooldown()
        self.cfg.auth.music_u = music_u
        self.cfg.auth.csrf = csrf
        self.cfg.auth.raw_cookie = ""
        self.cfg.loaded_from_file = True
        self.var_music_u.set(music_u)
        self.var_csrf.set(csrf)
        self.var_raw_cookie.set("")
        self.account_var.set(self._format_account_badge(account))
        logger.info(
            "Cookie 提取并保存成功: %s (MUSIC_U=%s, __csrf=%s)",
            self.cfg.config_path,
            mask_secret(music_u),
            mask_secret(csrf),
        )
        nick = account.nickname if account else "已保存（请点击“检查状态”确认昵称）"
        messagebox.showinfo(
            "登录成功",
            f"账号：{nick}\n凭证已保存至 {self.cfg.config_path}",
            parent=self.root,
        )

    def _open_qr_login(self) -> None:
        if self._running:
            return
        QrLoginDialog(
            self.root,
            self.cfg,
            on_success=self._on_cookie_login_success,
            on_switch_cookie=lambda: self.notebook.select(self.tab_settings),
        )

    def _check_status_async(self) -> None:
        if self._running:
            return
        if not self.cfg.auth.music_u:
            messagebox.showwarning("提示", "未配置 MUSIC_U，请先扫码登录或在配置页填写 Cookie。", parent=self.root)
            return

        self._set_busy(True, "检查状态中...")
        client = self._build_client()

        def _worker() -> None:
            try:
                account = client.get_account_info()
                task: DailyTaskInfo = client.get_daily_task()
                weekly_score = task.weekly_score
                try:
                    home_score = client.get_partner_weekly_score()
                    if home_score is not None:
                        weekly_score = home_score
                except Exception:
                    pass
                extra_count = len(task.extra_works)
                try:
                    extra_list = client.get_extra_works(default_task_id=task.task_id)
                    extra_count = sum(1 for w in extra_list if not w.completed)
                except Exception:
                    pass
                today = now_cst().strftime("%Y-%m-%d")
                done_base, done_extra = self.store.get_today_counts(account.user_id, today)
            except AuthExpiredError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("登录态失效", e, "登录失效"))
                return
            except RiskControlError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("风控拦截", e, "触发风控"))
                return
            except ApiRequestError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("查询失败", e, "空闲"))
                return

            def _apply() -> None:
                self.account_var.set(self._format_account_badge(account))
                self.card_base_var.set("已完成" if task.completed else "未完成")
                self.card_local_var.set(f"{done_base} / {done_extra}")
                self.card_weekly_var.set(f"{weekly_score:g}" if weekly_score is not None else "未知")
                if weekly_score is not None:
                    self.store.update_account_state(account.user_id, account.nickname, last_weekly_score=weekly_score)
                logger.info(
                    "状态检查完成: 账号=%s, 基础任务=%s, 基础/待评额外=%d/%d, 平台额外上限=%s, 本周积分=%s",
                    account.nickname,
                    "已完成" if task.completed else "未完成",
                    len(task.works),
                    extra_count,
                    task.platform_extra_limit if task.platform_extra_limit is not None else "未知",
                    weekly_score if weekly_score is not None else "未知",
                )
                self._set_busy(False, "空闲")

            self._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_cookie_async(self) -> None:
        if self._running:
            return
        if not self.cfg.auth.music_u:
            messagebox.showwarning("提示", "未配置 MUSIC_U，请先扫码登录。", parent=self.root)
            return

        self._set_busy(True, "续期中...")
        client = self._build_client()
        old_u, old_csrf = client.music_u, client.csrf

        def _worker() -> None:
            try:
                account = client.get_account_info()
                new_u, new_csrf = client.refresh_token()
            except AuthExpiredError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("登录态失效", e, "登录失效"))
                return
            except RiskControlError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("风控拦截", e, "触发风控"))
                return
            except ApiRequestError as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("续期失败", e, "空闲"))
                return

            changed = (new_u and new_u != old_u) or (new_csrf and new_csrf != old_csrf)
            if changed:
                save_cookies(self.cfg.config_path, new_u, new_csrf)

            self.store.update_account_state(
                account.user_id,
                account.nickname,
                last_refresh_cst=now_cst().strftime("%Y-%m-%d %H:%M:%S"),
            )

            def _apply() -> None:
                if changed:
                    self.cfg.auth.music_u = new_u
                    self.cfg.auth.csrf = new_csrf
                    self.var_music_u.set(new_u)
                    self.var_csrf.set(new_csrf)
                    logger.info("Cookie 已更新并写回 %s", self.cfg.config_path)
                else:
                    logger.info("账号 %s 登录态正常，Cookie 无需变更", account.nickname)
                self.account_var.set(self._format_account_badge(account))
                self._set_busy(False, "空闲")

            self._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _inspect_async(self) -> None:
        if self._running:
            return
        if not self.cfg.auth.music_u:
            messagebox.showwarning("提示", "未配置 MUSIC_U，请先扫码登录。", parent=self.root)
            return

        self._set_busy(True, "拉取接口中...")
        client = self._build_client()

        def _worker() -> None:
            try:
                raw = client.get_daily_task_raw()
                formatted = json.dumps(raw, ensure_ascii=False, indent=2)
            except (AuthExpiredError, RiskControlError, ApiRequestError) as exc:
                self._dispatch(lambda e=str(exc): self._on_simple_error("拉取失败", e, "空闲"))
                return

            def _apply() -> None:
                self._last_inspect_json = formatted
                self.inspect_text.config(state="normal")
                self.inspect_text.delete("1.0", "end")
                self.inspect_text.insert("1.0", formatted)
                self.inspect_text.config(state="disabled")
                logger.info("已拉取每日任务原始 JSON 结构")
                self._set_busy(False, "空闲")

            self._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_simple_error(self, title: str, message: str, state_label: str) -> None:
        logger.error("%s: %s", title, message)
        self._set_busy(False, state_label)
        messagebox.showerror(title, message, parent=self.root)

    def _start_run_async(self) -> None:
        if self._running:
            return
        try:
            cfg = self._collect_and_validate_config()
            strategy = RatingStrategy(cfg.strategy)
        except ValueError as exc:
            messagebox.showerror("策略参数错误", str(exc), parent=self.root)
            return

        if not cfg.auth.music_u:
            messagebox.showwarning("提示", "未配置 MUSIC_U，请先点击“扫码登录”或在配置页填写 Cookie。", parent=self.root)
            return

        # Apply dashboard quick toggles for this run
        run_dry = bool(self.quick_dry_run.get())
        cfg.strategy.enable_extra = bool(self.quick_extra.get())
        cfg.auth.auto_refresh = bool(self.quick_refresh.get())

        self._stop_event = threading.Event()
        stop_event = self._stop_event
        self._set_busy(True, "演练运行中..." if run_dry else "评分运行中...")

        client = self._build_client()
        runner = TaskRunner(
            config=cfg,
            client=client,
            strategy=strategy,
            store=self.store,
            stop_event=stop_event,
        )

        def _worker() -> None:
            try:
                summary = runner.run(dry_run=run_dry)
            except Exception as exc:
                logger.exception("任务执行发生未预期异常")
                self._dispatch(lambda e=str(exc): self._on_simple_error("运行异常", e, "异常"))
                return

            self._dispatch(lambda s=summary: self._on_run_finished(s))

        threading.Thread(target=_worker, daemon=True).start()

    def _begin_auto_run(self, remaining_sec: int) -> None:
        if self._destroyed or self._running:
            return
        if remaining_sec > 0:
            if not self._autorun_pending:
                self._autorun_pending = True
                logger.info("开机自启动：等待 %d 秒待网络就绪后自动开始评分（可点击“停止任务”取消）", remaining_sec)
            self.card_state_var.set(f"自启等待 ({remaining_sec}s)")
            self.stop_btn.config(state="normal")
            self._autorun_after_id = self.root.after(1000, lambda: self._begin_auto_run(remaining_sec - 1))
            return

        self._autorun_pending = False
        self._autorun_after_id = None
        logger.info("开机自启动：开始自动执行每日评分任务...")
        self._start_run_async()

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
            self._on_close()
            return
        self.card_state_var.set(f"已完成 ({remaining_sec}s 后关闭)")
        self._autoclose_after_id = self.root.after(1000, lambda: self._tick_auto_close(remaining_sec - 1))

    def _stop_run(self) -> None:
        if self._autorun_after_id is not None:
            try:
                self.root.after_cancel(self._autorun_after_id)
            except tk.TclError:
                pass
            self._autorun_after_id = None
            self._autorun_pending = False
            self.card_state_var.set("已取消自启")
            self.stop_btn.config(state="disabled")
            logger.warning("已取消本次开机自启动任务。")
            return
        if self._autoclose_after_id is not None:
            try:
                self.root.after_cancel(self._autoclose_after_id)
            except tk.TclError:
                pass
            self._autoclose_after_id = None
            self.card_state_var.set("已完成")
            logger.info("已中止自动关闭倒计时。")
        if self._stop_event is not None and not self._stop_event.is_set():
            self._stop_event.set()
            self.card_state_var.set("正在停止...")
            self.stop_btn.config(state="disabled")
            logger.warning("正在请求安全停止任务...")

    def _on_run_finished(self, summary: RunSummary) -> None:
        if summary.account is not None:
            self.account_var.set(self._format_account_badge(summary.account))
        if summary.weekly_score is not None:
            self.card_weekly_var.set(f"{summary.weekly_score:g}")
        if not summary.cancelled and summary.exit_code == 0:
            self.card_base_var.set("已完成" if summary.base_completed else "未完成")

        self._refresh_stats_view()

        if summary.cancelled:
            self._set_busy(False, "已停止")
        elif summary.exit_code == EXIT_AUTH_EXPIRED:
            self._set_busy(False, "登录失效")
            messagebox.showerror("登录态失效", summary.message, parent=self.root)
        elif summary.exit_code == EXIT_RISK_CONTROL:
            self._set_busy(False, "触发风控")
            messagebox.showerror("触发风控拦截", summary.message, parent=self.root)
        elif summary.exit_code != 0:
            self._set_busy(False, "执行失败")
            messagebox.showerror("执行失败", summary.message, parent=self.root)
        else:
            self._set_busy(False, "已完成")
            if not summary.circuit_broken and bool(self.quick_auto_close.get()):
                logger.info("任务已完成，5 秒后将自动关闭窗口（取消勾选“完成后自动关闭”可中止关闭）")
                self._tick_auto_close(5)

    def _on_close(self) -> None:
        self._destroyed = True
        if self._stop_event is not None:
            self._stop_event.set()
        for attr in ("_after_id", "_sched_after_id", "_autorun_after_id", "_autoclose_after_id"):
            timer_id = getattr(self, attr, None)
            if timer_id is not None:
                try:
                    self.root.after_cancel(timer_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        root_logger = logging.getLogger("ncmp_auto")
        if self._queue_handler in root_logger.handlers:
            root_logger.removeHandler(self._queue_handler)
        self.root.destroy()


def launch_gui(
    config_path: str | Path | None = None,
    debug: bool = False,
    *,
    auto_run: bool = False,
    auto_close: bool = False,
    startup_delay_sec: int = 0,
) -> int:
    """Create the Tk root window and run the desktop GUI event loop."""
    ensure_utf8_stdio()
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    NcmpGuiApp(
        root,
        config_path=config_path,
        debug=debug,
        auto_run=auto_run,
        auto_close=auto_close,
        startup_delay_sec=startup_delay_sec,
    )
    root.update_idletasks()
    win_w = max(root.winfo_width(), 980)
    win_h = max(root.winfo_height(), 700)
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max((screen_w - win_w) // 2, 0)
    pos_y = max((screen_h - win_h) // 2, 0)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
    root.deiconify()
    root.lift()
    root.focus_force()
    try:
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False))
    except tk.TclError:
        pass
    root.mainloop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ncmp-auto-gui", description="网易云音乐-音乐合伙人桌面图形界面")
    parser.add_argument("--config", default=None, help="配置文件路径（默认: config/setting.yaml）")
    parser.add_argument("--debug", action="store_true", help="启用 DEBUG 级别日志")
    parser.add_argument("--auto-run", action="store_true", help="启动后自动开始评分任务")
    parser.add_argument("--auto-close", action="store_true", help="任务正常完成后自动关闭窗口")
    parser.add_argument("--startup-delay", type=int, default=0, help="自启后等待联网秒数（默认 0）")
    args = parser.parse_args(argv)
    return launch_gui(
        config_path=args.config,
        debug=args.debug,
        auto_run=args.auto_run,
        auto_close=args.auto_close,
        startup_delay_sec=args.startup_delay,
    )


if __name__ == "__main__":
    raise SystemExit(main())
