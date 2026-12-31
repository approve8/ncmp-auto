"""Modal login and multi-account Cookie management dialogs with full theme support."""

from __future__ import annotations

import logging
import sys
import threading
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Callable

from ..api import AccountInfo, ApiRequestError, AuthExpiredError, NeteasePartnerClient, RiskControlError
from ..config import (
    AppConfig,
    CookieAccount,
    delete_cookie_account,
    find_cookie_account,
    get_active_account,
    mask_secret,
    rename_cookie_account,
    save_app_config,
    save_cookies,
    switch_cookie_account,
    upsert_cookie_account,
)
from ..cookie_extractor import (
    BrowserCandidate,
    CookieExtractBrowserClosed,
    CookieExtractCancelled,
    CookieExtractError,
    CookieExtractLaunchError,
    CookieExtractTimeout,
    extract_cookie_via_browser as _default_extract_cookie_via_browser,
    extract_cookies_from_text,
    find_chromium_browsers,
)
from ..qrcode_gen import encode_qr_matrix
from .lifecycle import TimerRegistry, UiDispatcher, safe_copy
from .theme import FONT_FAMILY, MONO_FAMILY, ThemePalette, apply_windows_titlebar_theme, get_palette

logger = logging.getLogger("ncmp_auto.gui")


def _gui_attr(name: str, fallback):
    """Resolve hookable symbols through `ncmp_auto.gui` so legacy `mock.patch` paths keep working."""
    mod = sys.modules.get("ncmp_auto.gui")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


class QrLoginDialog(tk.Toplevel):
    """Modal dialog handling NetEase QR-code login in background threads."""

    def __init__(
        self,
        parent: tk.Misc,
        cfg: AppConfig,
        on_success: Callable[[str, str, AccountInfo | None], None],
        on_switch_cookie: Callable[[], None] | None = None,
        *,
        palette: ThemePalette | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette or get_palette("light")
        self.title("网易云音乐扫码登录")
        self.configure(bg=self._palette.bg_card)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        apply_windows_titlebar_theme(self, self._palette.is_dark)

        self.cfg = cfg
        self.on_success = on_success
        self.on_switch_cookie = on_switch_cookie
        self._closed = threading.Event()
        self._dispatcher = UiDispatcher()
        self._timers = TimerRegistry(self)
        self._client: NeteasePartnerClient | None = None
        self._login_url = ""

        container = ttk.Frame(self, padding=18, style="Card.TFrame")
        container.pack(fill="both", expand=True)

        ttk.Label(container, text="请使用手机网易云音乐 App 扫码登录", style="CardTitle.TLabel").pack(pady=(0, 10))

        self.canvas = tk.Canvas(
            container,
            width=280,
            height=280,
            bg="#FFFFFF",
            highlightthickness=1,
            highlightbackground=self._palette.border,
        )
        self.canvas.pack(pady=(0, 10))

        self.status_var = tk.StringVar(value="正在获取登录二维码...")
        ttk.Label(container, textvariable=self.status_var, style="CardSub.TLabel", wraplength=280).pack(pady=(0, 8))

        self.url_var = tk.StringVar(value="")
        ttk.Entry(container, textvariable=self.url_var, width=40, state="readonly").pack(pady=(0, 10))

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
            text="扫码受限？前往官网提取 Cookie 导入",
            command=self._switch_to_cookie_import,
        ).pack(fill="x")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)
        self._poll_ui_queue()
        self._start_login_flow()

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = parent.winfo_rootx() + max((parent.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = parent.winfo_rooty() + max((parent.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if not self._closed.is_set():
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        if not self._closed.is_set():
            self._dispatcher.drain()

    def _poll_ui_queue(self) -> None:
        if self._closed.is_set():
            return
        self._drain_ui_queue()
        if not self._closed.is_set():
            self._timers.schedule("ui_poll", 40, self._poll_ui_queue)

    def _close(self) -> None:
        self._closed.set()
        self._timers.cancel_all()
        self._dispatcher.close()
        if self._client is not None:
            self._client.close()
            self._client = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    def _open_url(self) -> None:
        if self._login_url:
            webbrowser.open(self._login_url)

    def _copy_url(self) -> None:
        if self._login_url:
            safe_copy(self, self._login_url, notice="登录链接已复制到剪贴板")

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
            self.canvas.create_text(140, 125, text="二维码生成失败", fill="#1C1F26", font=(FONT_FAMILY, 10, "bold"), justify="center")
            self.canvas.create_text(
                140,
                160,
                text=f"{exc}\n可点击下方“在浏览器打开”登录",
                fill="#5E6675",
                font=(FONT_FAMILY, 9),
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
        self.canvas.create_text(140, 140, text="加载中...", fill="#5E6675", font=(FONT_FAMILY, 10))
        if self._client is not None:
            self._client.close()
        client = NeteasePartnerClient(api_config=self.cfg.api)
        self._client = client
        threading.Thread(target=self._worker, args=(client,), daemon=True).start()

    def _worker(self, client: NeteasePartnerClient | None = None) -> None:
        active_client = client or self._client
        if active_client is None:
            return
        try:
            unikey = active_client.create_qr_key()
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
                status = active_client.poll_qr_status(unikey)
            except RiskControlError as exc:
                self._dispatch(
                    lambda err=str(exc): self._on_error(
                        f"{err}\n如仍被拦截，请点击下方“前往官网提取 Cookie 导入”。"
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
                    account = active_client.get_account_info()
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
        on_success: Callable[..., None],
        on_open_settings: Callable[[], None] | None = None,
        *,
        persist_to_config: bool = True,
        account_name: str = "",
        palette: ThemePalette | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette or get_palette("light")
        self.title("一键提取 Cookie 登录")
        self.configure(bg=self._palette.bg_card)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        apply_windows_titlebar_theme(self, self._palette.is_dark)

        self.cfg = cfg
        self.on_success = on_success
        self.on_open_settings = on_open_settings
        self.persist_to_config = bool(persist_to_config)
        self.account_name = (account_name or "").strip()
        self._closed = threading.Event()
        self._stop_event: threading.Event | None = None
        self._user_cancelled = False
        self._dispatcher = UiDispatcher()
        self._timers = TimerRegistry(self)
        self._browsers: list[BrowserCandidate] = find_chromium_browsers()

        container = ttk.Frame(self, padding=18, style="Card.TFrame")
        container.pack(fill="both", expand=True)

        ttk.Label(container, text="网易云音乐 Cookie 一键登录", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text="绕过模拟扫码风控（8821），通过独立临时浏览器或剪贴板直接提取登录凭证。",
            style="CardSub.TLabel",
            wraplength=460,
        ).pack(anchor="w", pady=(3, 12))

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
        self.browse_btn = ttk.Button(row_sel, text="浏览...", width=7, command=self._pick_custom_browser)
        self.browse_btn.pack(side="left", padx=(6, 0))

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
        ttk.Label(browser_group, textvariable=self.status_var, style="CardSub.TLabel", wraplength=440).pack(anchor="w")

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
            wraplength=440,
        ).pack(anchor="w", pady=(0, 8))
        self.clip_btn = ttk.Button(clip_group, text="从剪贴板一键识别并保存", command=self._import_from_clipboard)
        self.clip_btn.pack(anchor="w")

        footer = ttk.Frame(container, style="Card.TFrame")
        footer.pack(fill="x")
        ttk.Button(footer, text="前往账号管理页", command=self._open_settings).pack(side="left")
        ttk.Button(footer, text="关闭", command=self._close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)
        self._poll_ui_queue()

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = parent.winfo_rootx() + max((parent.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = parent.winfo_rooty() + max((parent.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if not self._closed.is_set():
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        if not self._closed.is_set():
            self._dispatcher.drain()

    def _poll_ui_queue(self) -> None:
        if self._closed.is_set():
            return
        self._drain_ui_queue()
        if not self._closed.is_set():
            self._timers.schedule("ui_poll", 40, self._poll_ui_queue)

    def _set_busy(self, busy: bool) -> None:
        self.launch_btn.config(state="disabled" if (busy or not self._browsers) else "normal")
        self.cancel_btn.config(state="normal" if busy else "disabled")
        self.clip_btn.config(state="disabled" if busy else "normal")
        self.browser_combo.config(state="disabled" if (busy or not self._browsers) else "readonly")
        self.browse_btn.config(state="disabled" if busy else "normal")

    def _pick_custom_browser(self) -> None:
        fd = _gui_attr("filedialog", filedialog)
        mb = _gui_attr("messagebox", messagebox)
        chosen_path = fd.askopenfilename(
            parent=self,
            title="选择 Chromium 内核浏览器（如 chrome.exe / msedge.exe）",
            filetypes=[("浏览器程序", "*.exe"), ("所有文件", "*.*")],
        )
        if not chosen_path:
            return
        path = Path(chosen_path)
        if not path.is_file():
            mb.showerror("文件无效", f"所选文件不存在：\n{chosen_path}", parent=self)
            return
        label = f"自定义 ({path.name})"
        existing = [b for b in self._browsers if str(b.path) != str(path)]
        cand = BrowserCandidate(name=label, path=path)
        self._browsers = [cand, *existing]
        self.browser_combo.config(values=[b.name for b in self._browsers], state="readonly")
        self.browser_var.set(label)
        self.launch_btn.config(state="normal")
        self.status_var.set(f"已选择浏览器：{path.name}\n点击“打开官网登录并自动提取”开始。")

    def _selected_browser(self) -> BrowserCandidate | None:
        name = self.browser_var.get()
        for cand in self._browsers:
            if cand.name == name:
                return cand
        return self._browsers[0] if self._browsers else None

    def _start_browser_extract(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        extractor = _gui_attr("extract_cookie_via_browser", _default_extract_cookie_via_browser)
        browser = self._selected_browser()
        if browser is None:
            mb.showerror(
                "未找到可用浏览器",
                "未检测到 Google Chrome 或 Microsoft Edge。\n\n"
                "请点击“浏览...”手动指定浏览器 .exe，或使用下方“从剪贴板一键识别并保存”。",
                parent=self,
            )
            return
        self._user_cancelled = False
        self._stop_event = threading.Event()
        stop_ev = self._stop_event
        self._set_busy(True)

        def _worker() -> None:
            try:
                extracted = extractor(
                    browser=browser,
                    stop_event=stop_ev,
                    on_status=lambda msg: self._dispatch(lambda m=msg: self.status_var.set(m)),
                )
            except (CookieExtractBrowserClosed, CookieExtractCancelled) as exc:
                msg = str(exc)

                def _on_cancel_or_close() -> None:
                    self._set_busy(False)
                    self.status_var.set(msg)
                    if not self._user_cancelled and not self._closed.is_set():
                        logger.warning("自动提取 Cookie 中断: %s", msg)
                        mb.showwarning(
                            "未能自动提取到 Cookie",
                            f"{msg}\n\n"
                            "可能原因：\n"
                            "1. 尚未在弹出的网页中完成登录就关闭了浏览器；\n"
                            "2. 浏览器复用了后台旧进程导致未能捕获新会话。\n\n"
                            "建议：改选 Google Chrome 或在任务管理器结束浏览器残留进程后重试；\n"
                            "也可在常用浏览器登录 music.163.com 后使用下方“从剪贴板一键识别并保存”。",
                            parent=self,
                        )

                self._dispatch(_on_cancel_or_close)
                return
            except (CookieExtractLaunchError, CookieExtractTimeout, CookieExtractError) as exc:
                msg = str(exc)
                logger.error("自动提取 Cookie 失败: %s", msg)

                def _on_extract_error() -> None:
                    self._set_busy(False)
                    self.status_var.set(f"提取失败：{msg}")
                    if not self._closed.is_set():
                        mb.showerror(
                            "自动提取 Cookie 失败",
                            f"{msg}\n\n"
                            "替代方案：可在平时常用的浏览器登录 music.163.com，"
                            "按 F12 复制任意请求（cURL / Cookie）后点击下方“从剪贴板一键识别并保存”。",
                            parent=self,
                        )

                self._dispatch(_on_extract_error)
                return
            self._verify_and_save(extracted.music_u, extracted.csrf)

        threading.Thread(target=_worker, daemon=True).start()

    def _cancel_browser_extract(self) -> None:
        self._user_cancelled = True
        if self._stop_event is not None:
            self._stop_event.set()
            self.status_var.set("正在关闭登录浏览器...")
            self.cancel_btn.config(state="disabled")

    def _import_from_clipboard(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        try:
            text = self.clipboard_get()
        except tk.TclError:
            mb.showwarning("剪贴板为空", "未读取到文本内容，请先复制 Cookie 后再试。", parent=self)
            return
        music_u, csrf = extract_cookies_from_text(text)
        if not music_u:
            mb.showwarning(
                "未识别到 MUSIC_U",
                "剪贴板内容中未找到有效的 MUSIC_U 字段。\n支持完整 Cookie、cURL / fetch、JSON 或纯 MUSIC_U。",
                parent=self,
            )
            return
        self._set_busy(True)
        self.status_var.set("正在校验剪贴板中的 Cookie...")
        threading.Thread(target=self._verify_and_save, args=(music_u, csrf), daemon=True).start()

    def _verify_and_save(self, music_u: str, csrf: str) -> None:
        mb = _gui_attr("messagebox", messagebox)
        account: AccountInfo | None = None
        try:
            with NeteasePartnerClient(api_config=self.cfg.api, music_u=music_u, csrf=csrf) as client:
                account = client.get_account_info()
        except AuthExpiredError as exc:
            msg = str(exc)
            logger.error("提取到的 Cookie 未通过登录校验: %s", msg)

            def _on_auth_invalid() -> None:
                self._set_busy(False)
                self.status_var.set(f"Cookie 校验失败：{msg}")
                if not self._closed.is_set():
                    mb.showerror(
                        "Cookie 无效或登录未生效",
                        f"提取到的凭证未通过网易云登录校验：\n{msg}\n\n"
                        "请确认已在弹出的网页内完成登录，再重新提取。",
                        parent=self,
                    )

            self._dispatch(_on_auth_invalid)
            return
        except (RiskControlError, ApiRequestError) as exc:
            verify_err = str(exc)
            if self.persist_to_config:
                save_cookies(self.cfg.config_path, music_u, csrf, name=self.account_name)
            logger.warning("已提取并保存 Cookie，但校验账号接口异常: %s", verify_err)

            def _on_verify_warn() -> None:
                if not self._closed.is_set():
                    mb.showwarning(
                        "Cookie 已保存（校验接口异常）",
                        f"Cookie 已保存至配置文件，但拉取账号信息时遇到异常：\n{verify_err}\n\n"
                        "可稍后在主界面点击“检查状态”重试。",
                        parent=self,
                    )
                try:
                    self.on_success(music_u, csrf, None, show_popup=False)
                except TypeError:
                    self.on_success(music_u, csrf, None)
                self._close()

            self._dispatch(_on_verify_warn)
            return

        if self.persist_to_config:
            save_cookies(
                self.cfg.config_path,
                music_u,
                csrf,
                name=self.account_name,
                user_id=account.user_id if account else "",
                nickname=account.nickname if account else "",
            )

        def _finish() -> None:
            self.on_success(music_u, csrf, account)
            self._close()

        self._dispatch(_finish)

    def _open_settings(self) -> None:
        cb = self.on_open_settings
        self._close()
        if cb is not None:
            cb()

    def _close(self) -> None:
        self._user_cancelled = True
        self._closed.set()
        self._timers.cancel_all()
        self._dispatcher.close()
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class _PasteCookieAccountDialog(tk.Toplevel):
    """Small modal dialog to add a new account Cookie by pasting text or clipboard."""

    def __init__(
        self,
        parent: tk.Misc,
        cfg: AppConfig,
        on_added: Callable[[str, str, str, AccountInfo | None], None],
        *,
        palette: ThemePalette | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette or get_palette("light")
        self.title("粘贴 / 剪贴板添加账号 Cookie")
        self.configure(bg=self._palette.bg_card)
        self.geometry("520x350")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        apply_windows_titlebar_theme(self, self._palette.is_dark)

        self.cfg = cfg
        self.on_added = on_added
        self._closed = threading.Event()
        self._dispatcher = UiDispatcher()
        self._timers = TimerRegistry(self)

        box = ttk.Frame(self, padding=16, style="Card.TFrame")
        box.pack(fill="both", expand=True)

        ttk.Label(box, text="备注名（可选，校验后默认使用网易云昵称）:", style="CardSub.TLabel").pack(anchor="w")
        self.name_var = tk.StringVar()
        ttk.Entry(box, textvariable=self.name_var).pack(fill="x", pady=(4, 10))

        hdr = ttk.Frame(box, style="Card.TFrame")
        hdr.pack(fill="x")
        ttk.Label(hdr, text="粘贴 Cookie / cURL / fetch / JSON / 纯 MUSIC_U:", style="CardSub.TLabel").pack(side="left")
        ttk.Button(hdr, text="读取剪贴板", style="Compact.TButton", command=self._paste_clipboard).pack(side="right")

        self.text_box = ScrolledText(
            box,
            height=7,
            font=(MONO_FAMILY, 9),
            wrap="word",
            bg=self._palette.bg_input,
            fg=self._palette.text_primary,
            insertbackground=self._palette.text_primary,
            highlightthickness=1,
            highlightbackground=self._palette.border_strong,
            relief="flat",
        )
        self.text_box.pack(fill="both", expand=True, pady=(4, 8))

        self.status_var = tk.StringVar(value="支持同时管理多个账号，保存后可随时一键切换。")
        ttk.Label(box, textvariable=self.status_var, style="CardSub.TLabel", wraplength=480).pack(anchor="w", pady=(0, 8))

        btns = ttk.Frame(box, style="Card.TFrame")
        btns.pack(fill="x")
        self.submit_btn = ttk.Button(btns, text="校验并添加", command=self._submit, style="Accent.TButton")
        self.submit_btn.pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="取消", command=self._close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)
        self._poll_ui_queue()

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = parent.winfo_rootx() + max((parent.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = parent.winfo_rooty() + max((parent.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if not self._closed.is_set():
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        if not self._closed.is_set():
            self._dispatcher.drain()

    def _poll_ui_queue(self) -> None:
        if self._closed.is_set():
            return
        self._drain_ui_queue()
        if not self._closed.is_set():
            self._timers.schedule("ui_poll", 40, self._poll_ui_queue)

    def _paste_clipboard(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        try:
            text = self.clipboard_get()
        except tk.TclError:
            mb.showwarning("剪贴板为空", "未读取到文本内容。", parent=self)
            return
        self.text_box.delete("1.0", "end")
        self.text_box.insert("1.0", text)

    def _submit(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        raw = self.text_box.get("1.0", "end").strip()
        music_u, csrf = extract_cookies_from_text(raw)
        if not music_u:
            mb.showwarning("未识别到 MUSIC_U", "输入中未找到有效的 MUSIC_U 字段。", parent=self)
            return
        name = self.name_var.get().strip()
        self.submit_btn.config(state="disabled")
        self.status_var.set("正在校验账号信息...")

        def _worker() -> None:
            try:
                with NeteasePartnerClient(api_config=self.cfg.api, music_u=music_u, csrf=csrf) as client:
                    account = client.get_account_info()
            except AuthExpiredError as exc:
                msg = str(exc)
                self._dispatch(
                    lambda m=msg: (
                        self.submit_btn.config(state="normal"),
                        self.status_var.set(f"校验失败：{m}"),
                        mb.showerror("Cookie 无效", f"登录态校验失败：\n{m}", parent=self),
                    )
                )
                return
            except (RiskControlError, ApiRequestError) as exc:
                msg = str(exc)

                def _warn_add(m: str = msg) -> None:
                    mb.showwarning(
                        "已添加（暂未校验昵称）",
                        f"网络或接口异常，已先保存该 Cookie：\n{m}",
                        parent=self,
                    )
                    self.on_added(name, music_u, csrf, None)
                    self._close()

                self._dispatch(_warn_add)
                return

            self._dispatch(lambda acc=account: (self.on_added(name, music_u, csrf, acc), self._close()))

        threading.Thread(target=_worker, daemon=True).start()

    def _close(self) -> None:
        self._closed.set()
        self._timers.cancel_all()
        self._dispatcher.close()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class CookieManagerDialog(tk.Toplevel):
    """Modal dialog for managing multiple NetEase accounts and switching active Cookies."""

    def __init__(
        self,
        parent: tk.Misc,
        cfg: AppConfig,
        on_accounts_changed: Callable[[str | None], None],
        *,
        palette: ThemePalette | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette or get_palette("light")
        self.title("Cookie 账号管理与切换")
        self.configure(bg=self._palette.bg_card)
        self.geometry("840x500")
        self.minsize(720, 420)
        self.transient(parent.winfo_toplevel())
        self.grab_set()
        apply_windows_titlebar_theme(self, self._palette.is_dark)

        self.cfg = cfg
        self.on_accounts_changed = on_accounts_changed
        self._closed = threading.Event()
        self._dispatcher = UiDispatcher()
        self._timers = TimerRegistry(self)
        self._statuses: dict[str, str] = {}
        self._checking = False

        container = ttk.Frame(self, padding=16, style="Card.TFrame")
        container.pack(fill="both", expand=True)

        ttk.Label(container, text="Cookie 账号管理与切换", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            container,
            text="保存多个网易云账号 Cookie，一键切换、批量检测有效性或新增账号（凭证仅保存在本地配置，列表脱敏显示）。",
            style="CardSub.TLabel",
            wraplength=780,
        ).pack(anchor="w", pady=(3, 10))

        table_frame = ttk.Frame(container, style="Card.TFrame")
        table_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("active", "name", "user_id", "nickname", "cookie", "status", "updated")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        headings = {
            "active": ("当前", 58),
            "name": ("备注名", 118),
            "user_id": ("userId", 96),
            "nickname": ("网易云昵称", 118),
            "cookie": ("MUSIC_U (脱敏)", 126),
            "status": ("校验状态", 94),
            "updated": ("更新时间", 136),
        }
        for col, (title, width) in headings.items():
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w" if col in {"name", "nickname", "updated"} else "center")

        yscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _ev: self._switch_selected())

        row1 = ttk.Frame(container, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 6))
        self.switch_btn = ttk.Button(row1, text="切换为当前账号", command=self._switch_selected, style="Accent.TButton")
        self.switch_btn.pack(side="left", padx=(0, 6))
        self.add_browser_btn = ttk.Button(row1, text="+ 浏览器一键添加", command=self._add_via_browser)
        self.add_browser_btn.pack(side="left", padx=(0, 6))
        self.add_paste_btn = ttk.Button(row1, text="+ 粘贴/剪贴板导入", command=self._add_via_paste)
        self.add_paste_btn.pack(side="left", padx=(0, 6))

        self.hint_var = tk.StringVar(value="提示：双击任意账号行可快速切换")
        ttk.Label(row1, textvariable=self.hint_var, style="CardSub.TLabel").pack(side="right")

        row2 = ttk.Frame(container, style="Card.TFrame")
        row2.pack(fill="x")
        self.check_all_btn = ttk.Button(row2, text="批量检测有效性", command=self._check_all_async)
        self.check_all_btn.pack(side="left", padx=(0, 6))
        self.rename_btn = ttk.Button(row2, text="重命名备注", command=self._rename_selected)
        self.rename_btn.pack(side="left", padx=(0, 6))
        self.delete_btn = ttk.Button(row2, text="删除账号", style="Danger.TButton", command=self._delete_selected)
        self.delete_btn.pack(side="left")
        ttk.Button(row2, text="关闭", command=self._close).pack(side="right")

        self._refresh_table()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._center_over_parent(parent)
        self._poll_ui_queue()

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        x = parent.winfo_rootx() + max((parent.winfo_width() - 840) // 2, 0)
        y = parent.winfo_rooty() + max((parent.winfo_height() - 500) // 2, 0)
        self.geometry(f"+{x}+{y}")

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if not self._closed.is_set():
            self._dispatcher.post(fn)

    def _drain_ui_queue(self) -> None:
        if not self._closed.is_set():
            self._dispatcher.drain()

    def _poll_ui_queue(self) -> None:
        if self._closed.is_set():
            return
        self._drain_ui_queue()
        if not self._closed.is_set():
            self._timers.schedule("ui_poll", 40, self._poll_ui_queue)

    def _selected_account_id(self) -> str | None:
        sel = self.tree.selection()
        return str(sel[0]) if sel else None

    def _refresh_table(self, select_id: str | None = None) -> None:
        prev = select_id or self._selected_account_id()
        for item in self.tree.get_children():
            self.tree.delete(item)
        active = get_active_account(self.cfg)
        active_id = active.id if active else ""
        for acc in self.cfg.accounts:
            is_cur = "● 当前" if acc.id == active_id else ""
            status_txt = self._statuses.get(acc.id, "未检测")
            self.tree.insert(
                "",
                "end",
                iid=acc.id,
                values=(
                    is_cur,
                    acc.name,
                    acc.user_id or "-",
                    acc.nickname or "-",
                    mask_secret(acc.music_u),
                    status_txt,
                    acc.updated_at or "-",
                ),
            )
        target_sel = (
            prev
            if (prev and self.tree.exists(prev))
            else (active_id if (active_id and self.tree.exists(active_id)) else None)
        )
        if target_sel:
            self.tree.selection_set(target_sel)
            self.tree.see(target_sel)

    def _switch_selected(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        acc_id = self._selected_account_id()
        if not acc_id:
            mb.showinfo("提示", "请先在列表中选择一个账号。", parent=self)
            return
        try:
            acc = switch_cookie_account(self.cfg, acc_id)
        except KeyError as exc:
            mb.showerror("切换失败", str(exc), parent=self)
            return
        save_app_config(self.cfg)
        self._refresh_table(select_id=acc.id)
        self.on_accounts_changed(acc.id)
        self.hint_var.set(f"已切换为：{acc.name}")

    def _on_new_account_extracted(
        self,
        name: str,
        music_u: str,
        csrf: str,
        account: AccountInfo | None,
    ) -> None:
        acc = upsert_cookie_account(
            self.cfg,
            music_u=music_u,
            csrf=csrf,
            name=name,
            user_id=account.user_id if account else "",
            nickname=account.nickname if account else "",
            set_active=True,
        )
        if account is not None:
            self._statuses[acc.id] = "有效 ✓"
        save_app_config(self.cfg)
        self._refresh_table(select_id=acc.id)
        self.on_accounts_changed(acc.id)
        self.hint_var.set(f"已添加并切换到：{acc.name}")

    def _add_via_browser(self) -> None:
        sd = _gui_attr("simpledialog", simpledialog)
        remark = sd.askstring(
            "添加账号备注（可选）",
            "可输入该账号的备注名（如“小号”、“主号”），留空将自动使用网易云昵称：",
            parent=self,
        )
        if remark is None:
            return
        remark = remark.strip()
        CookieLoginDialog(
            self,
            self.cfg,
            persist_to_config=False,
            account_name=remark,
            palette=self._palette,
            on_success=lambda u, c, acc, show_popup=True: self._on_new_account_extracted(remark, u, c, acc),
        )

    def _add_via_paste(self) -> None:
        _PasteCookieAccountDialog(self, self.cfg, on_added=self._on_new_account_extracted, palette=self._palette)

    def _rename_selected(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        sd = _gui_attr("simpledialog", simpledialog)
        acc_id = self._selected_account_id()
        if not acc_id:
            mb.showinfo("提示", "请先选择要重命名的账号。", parent=self)
            return
        acc = find_cookie_account(self.cfg, acc_id)
        if acc is None:
            return
        new_name = sd.askstring(
            "重命名备注",
            f"请输入账号「{acc.name}」的新备注名：",
            initialvalue=acc.name,
            parent=self,
        )
        if new_name is None:
            return
        try:
            rename_cookie_account(self.cfg, acc.id, new_name)
        except ValueError as exc:
            mb.showwarning("提示", str(exc), parent=self)
            return
        save_app_config(self.cfg)
        self._refresh_table(select_id=acc.id)
        self.on_accounts_changed(None)
        self.hint_var.set(f"已重命名为：{acc.name}")

    def _delete_selected(self) -> None:
        mb = _gui_attr("messagebox", messagebox)
        acc_id = self._selected_account_id()
        if not acc_id:
            mb.showinfo("提示", "请先选择要删除的账号。", parent=self)
            return
        acc = find_cookie_account(self.cfg, acc_id)
        if acc is None:
            return
        confirmed = mb.askyesno(
            "确认删除",
            f"确定要删除保存的账号「{acc.name}」吗？\n"
            "（仅删除本地 Cookie 记录，不会影响网易云账号本身及历史评定记录）",
            parent=self,
        )
        if not confirmed:
            return
        delete_cookie_account(self.cfg, acc.id)
        self._statuses.pop(acc.id, None)
        save_app_config(self.cfg)
        active = get_active_account(self.cfg)
        self._refresh_table(select_id=active.id if active else None)
        self.on_accounts_changed(active.id if active else "")
        self.hint_var.set(f"已删除账号：{acc.name}")

    def _check_all_async(self) -> None:
        if self._checking or not self.cfg.accounts:
            return
        self._checking = True
        self.check_all_btn.config(state="disabled")
        self.hint_var.set("正在并发检测账号有效性...")
        snapshot = [CookieAccount(**vars(a)) for a in self.cfg.accounts]
        api_cfg = self.cfg.api

        def _worker() -> None:
            updated_info: list[tuple[str, str, str, str]] = []
            total = len(snapshot)

            def _check_one(acc: CookieAccount) -> tuple[str, str, str, str]:
                with NeteasePartnerClient(api_config=api_cfg, music_u=acc.music_u, csrf=acc.csrf) as client:
                    try:
                        info = client.get_account_info()
                        return (acc.id, "有效 ✓", info.user_id, info.nickname)
                    except AuthExpiredError:
                        return (acc.id, "已失效 ✗", "", "")
                    except RiskControlError:
                        return (acc.id, "风控 ⚠️", "", "")
                    except ApiRequestError:
                        return (acc.id, "网络异常", "", "")

            done_cnt = 0
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(_check_one, acc) for acc in snapshot]
                for fut in as_completed(futures):
                    res = fut.result()
                    updated_info.append(res)
                    done_cnt += 1
                    acc_id, st, _uid, _nick = res

                    def _stream_row(aid: str = acc_id, status_val: str = st, d: int = done_cnt) -> None:
                        self._statuses[aid] = status_val
                        if self.tree.exists(aid):
                            vals = list(self.tree.item(aid, "values"))
                            if len(vals) >= 6:
                                vals[5] = status_val
                                self.tree.item(aid, values=vals)
                        self.hint_var.set(f"正在并发检测 {d}/{total}...")

                    self._dispatch(_stream_row)

            def _apply() -> None:
                dirty = False
                for acc_id, st, uid, nick in updated_info:
                    self._statuses[acc_id] = st
                    target = find_cookie_account(self.cfg, acc_id)
                    if target is not None and (uid or nick):
                        if uid and target.user_id != uid:
                            target.user_id = uid
                            dirty = True
                        if nick and target.nickname != nick:
                            target.nickname = nick
                            dirty = True
                            if target.name == "默认账号" or target.name.startswith("账号 "):
                                target.name = nick
                if dirty:
                    save_app_config(self.cfg)
                    self.on_accounts_changed(None)
                self._checking = False
                self.check_all_btn.config(state="normal")
                self._refresh_table()
                valid_cnt = sum(1 for _, st, _, _ in updated_info if st.startswith("有效"))
                self.hint_var.set(f"检测完成：{valid_cnt}/{len(updated_info)} 个账号有效")

            self._dispatch(_apply)

        threading.Thread(target=_worker, daemon=True).start()

    def _close(self) -> None:
        self._closed.set()
        self._timers.cancel_all()
        self._dispatcher.close()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class OnboardingWizardDialog(tk.Toplevel):
    """Lightweight 3-step onboarding wizard for first-time setup (cookie -> preset -> offline sim)."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        palette: ThemePalette,
        initial_target: float = 340.0,
        skip_default: bool = False,
        on_import_cookie: Callable[[], None] | None = None,
        on_paste_cookie: Callable[[], None] | None = None,
        on_apply_preset: Callable[[str, float], None] | None = None,
        on_run_sim: Callable[[], None] | None = None,
        on_skip_changed: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._on_import_cookie = on_import_cookie
        self._on_paste_cookie = on_paste_cookie
        self._on_apply_preset = on_apply_preset
        self._on_run_sim = on_run_sim
        self._on_skip_changed = on_skip_changed
        self._step = 0

        self.title("新手引导 · 3 步快速开始")
        self.configure(bg=palette.bg_card)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())

        from ..config import STRATEGY_PRESETS

        self._presets = STRATEGY_PRESETS
        self.preset_var = tk.StringVar(value=STRATEGY_PRESETS[0].key)
        self.target_var = tk.StringVar(value=f"{initial_target:g}")
        self.skip_var = tk.BooleanVar(value=bool(skip_default))

        root_box = ttk.Frame(self, padding=18, style="Card.TFrame")
        root_box.pack(fill="both", expand=True)

        self._step_title_var = tk.StringVar(value="")
        ttk.Label(root_box, textvariable=self._step_title_var, style="CardTitle.TLabel").pack(anchor="w", pady=(0, 10))

        self._body = ttk.Frame(root_box, style="Card.TFrame", width=430, height=175)
        self._body.pack(fill="both", expand=True, pady=(0, 12))
        self._body.pack_propagate(False)

        footer = ttk.Frame(root_box, style="Card.TFrame")
        footer.pack(fill="x")
        ttk.Checkbutton(
            footer,
            text="下次启动不再提示",
            variable=self.skip_var,
            style="Card.TCheckbutton",
            command=self._emit_skip,
        ).pack(side="left")

        self._next_btn = ttk.Button(footer, text="下一步", style="Accent.TButton", command=self._next)
        self._next_btn.pack(side="right")
        self._prev_btn = ttk.Button(footer, text="上一步", style="Compact.TButton", command=self._prev)
        self._prev_btn.pack(side="right", padx=(0, 6))
        ttk.Button(footer, text="关闭", style="Compact.TButton", command=self._close).pack(side="right", padx=(0, 6))

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _e: self._close())
        self._render_step()

        self.update_idletasks()
        top = parent.winfo_toplevel()
        x = top.winfo_rootx() + max((top.winfo_width() - self.winfo_reqwidth()) // 2, 0)
        y = top.winfo_rooty() + max((top.winfo_height() - self.winfo_reqheight()) // 2, 0)
        self.geometry(f"+{x}+{y}")
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _emit_skip(self) -> None:
        if self._on_skip_changed is not None:
            self._on_skip_changed(bool(self.skip_var.get()))

    def _render_step(self) -> None:
        for w in self._body.winfo_children():
            w.destroy()

        if self._step == 0:
            self._step_title_var.set("第 1/3 步：导入网易云账号 Cookie")
            ttk.Label(
                self._body,
                text="推荐通过独立临时浏览器登录自动提取 Cookie（无需安装插件，也不影响原有浏览器），或从剪贴板智能识别导入。",
                style="CardSub.TLabel",
                wraplength=410,
                justify="left",
            ).pack(anchor="w", pady=(0, 12))
            btns = ttk.Frame(self._body, style="Card.TFrame")
            btns.pack(anchor="w")
            ttk.Button(
                btns,
                text="一键提取 Cookie",
                style="Accent.TButton",
                command=lambda: self._on_import_cookie() if self._on_import_cookie else None,
            ).pack(side="left", padx=(0, 8))
            ttk.Button(
                btns,
                text="剪贴板粘贴导入",
                style="Compact.TButton",
                command=lambda: self._on_paste_cookie() if self._on_paste_cookie else None,
            ).pack(side="left")
            ttk.Label(self._body, text="也可以先点“下一步”稍后在「账号管理」配置。", style="CardMuted.TLabel").pack(anchor="w", pady=(14, 0))
            self._prev_btn.config(state="disabled")
            self._next_btn.config(text="下一步")
        elif self._step == 1:
            self._step_title_var.set("第 2/3 步：选择策略预设与本期目标分数")
            for preset in self._presets:
                ttk.Radiobutton(
                    self._body,
                    text=f"{preset.label} — {preset.summary}",
                    value=preset.key,
                    variable=self.preset_var,
                    style="Card.TRadiobutton",
                ).pack(anchor="w", pady=4)
            trow = ttk.Frame(self._body, style="Card.TFrame")
            trow.pack(anchor="w", pady=(12, 0))
            ttk.Label(trow, text="本期目标分数：", style="CardSub.TLabel").pack(side="left")
            ttk.Entry(trow, textvariable=self.target_var, width=10).pack(side="left", padx=(4, 4))
            ttk.Label(trow, text="分（建议 ≥340 分稳妥保级）", style="CardMuted.TLabel").pack(side="left")
            self._prev_btn.config(state="normal")
            self._next_btn.config(text="应用预设并下一步")
        else:
            self._step_title_var.set("第 3/3 步：离线模拟体验（零网络请求）")
            ttk.Label(
                self._body,
                text="建议先运行一次完全离线模拟演练，验证日历、历史记录与界面状态是否正常。演练不会联网，也不会改动正式计数。",
                style="CardSub.TLabel",
                wraplength=410,
                justify="left",
            ).pack(anchor="w", pady=(0, 14))
            ttk.Button(
                self._body,
                text="运行离线模拟演练",
                style="Accent.TButton",
                command=lambda: self._on_run_sim() if self._on_run_sim else None,
            ).pack(anchor="w")
            ttk.Label(
                self._body,
                text="点击“完成”即可进入控制台（随时可在「诊断中心」重新打开引导）。",
                style="CardMuted.TLabel",
            ).pack(anchor="w", pady=(14, 0))
            self._prev_btn.config(state="normal")
            self._next_btn.config(text="完成")

    def _prev(self) -> None:
        if self._step > 0:
            self._step -= 1
            self._render_step()

    def _next(self) -> None:
        if self._step == 1 and self._on_apply_preset is not None:
            try:
                tgt = float(self.target_var.get().strip() or "340")
                if tgt <= 0:
                    tgt = 340.0
            except ValueError:
                tgt = 340.0
            self._on_apply_preset(self.preset_var.get(), tgt)
        if self._step < 2:
            self._step += 1
            self._render_step()
        else:
            self._emit_skip()
            self._close()

    def _close(self) -> None:
        self._emit_skip()
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass
