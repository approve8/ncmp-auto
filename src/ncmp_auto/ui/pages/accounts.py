"""Page 2: 账号管理 (Accounts) — multi-account table, batch validation, and credential import."""

from __future__ import annotations

import threading
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import messagebox, simpledialog, ttk
from typing import TYPE_CHECKING

from ...api import ApiRequestError, AuthExpiredError, NeteasePartnerClient, RiskControlError
from ...config import (
    CookieAccount,
    delete_cookie_account,
    find_cookie_account,
    get_active_account,
    mask_secret,
    rename_cookie_account,
    save_app_config,
    upsert_cookie_account,
)
from ..dialogs import CookieLoginDialog, _PasteCookieAccountDialog
from ..theme import ThemePalette
from ..widgets import CardFrame, EmptyStatePanel

if TYPE_CHECKING:
    from ..app import NcmpGuiApp


class AccountsPage(ttk.Frame):
    """Full-page multi-account manager and masked Cookie credential editor."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []
        self._statuses: dict[str, str] = {}
        self._checking = False

        # Card 1: Multi-account list & toolbar
        list_card = CardFrame(self, p, padding=(14, 12))
        list_card.pack(fill="both", expand=True, pady=(0, 12))
        self._cards.append(list_card)

        hdr = ttk.Frame(list_card.inner, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 8))
        ttk.Label(hdr, text="已保存账号列表（凭证全程脱敏显示）", style="CardTitle.TLabel").pack(side="left")
        app.accounts_hint_var = tk.StringVar(value="双击任意账号行可快速切换")
        ttk.Label(hdr, textvariable=app.accounts_hint_var, style="CardMuted.TLabel").pack(side="right")

        toolbar = ttk.Frame(list_card.inner, style="Card.TFrame")
        toolbar.pack(fill="x", pady=(0, 10))
        ttk.Button(toolbar, text="+ 浏览器一键提取", style="Accent.TButton", command=self._add_via_browser).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="+ 粘贴/剪贴板导入", style="Compact.TButton", command=self._add_via_paste).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="扫码登录 (备选)", style="Compact.TButton", command=app._open_qr_login).pack(side="left", padx=(0, 6))
        self.check_all_btn = ttk.Button(toolbar, text="批量检测有效性", style="Compact.TButton", command=self._check_all_async)
        self.check_all_btn.pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="刷新当前 Cookie", style="Compact.TButton", command=app._refresh_cookie_async).pack(side="left")

        table_wrap = tk.Frame(list_card.inner, bg=p.border, bd=0)
        table_wrap.pack(fill="both", expand=True, pady=(0, 10))
        self._table_wrap = table_wrap

        table_inner = ttk.Frame(table_wrap, style="Card.TFrame")
        table_inner.pack(fill="both", expand=True, padx=1, pady=1)

        columns = ("active", "enabled", "name", "user_id", "nickname", "target", "cookie", "status", "updated")
        app.accounts_tree = ttk.Treeview(table_inner, columns=columns, show="headings", selectmode="browse", height=7)
        headings = {
            "active": ("当前", 58),
            "enabled": ("批量参与", 70),
            "name": ("备注名", 116),
            "user_id": ("userId", 96),
            "nickname": ("网易云昵称", 112),
            "target": ("目标分", 88),
            "cookie": ("MUSIC_U (脱敏)", 118),
            "status": ("校验状态", 88),
            "updated": ("更新时间", 136),
        }
        for col, (title, width) in headings.items():
            app.accounts_tree.heading(col, text=title)
            app.accounts_tree.column(col, width=width, anchor="w" if col in {"name", "nickname", "updated"} else "center")

        yscroll = ttk.Scrollbar(table_inner, orient="vertical", command=app.accounts_tree.yview)
        app.accounts_tree.configure(yscrollcommand=yscroll.set)
        app.accounts_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        app.accounts_tree.bind("<Double-1>", lambda _e: self._switch_selected())

        self._empty_panel = EmptyStatePanel(
            table_inner,
            p,
            icon="◎",
            title="尚未保存任何账号",
            subtitle="点击上方“+ 浏览器一键提取”或“+ 粘贴/剪贴板导入”添加网易云账号。",
        )

        row_actions = ttk.Frame(list_card.inner, style="Card.TFrame")
        row_actions.pack(fill="x")
        ttk.Button(row_actions, text="设为当前账号", style="Compact.TButton", command=self._switch_selected).pack(side="left", padx=(0, 6))
        ttk.Button(row_actions, text="启用/暂停批量", style="Compact.TButton", command=self._toggle_enabled_selected).pack(side="left", padx=(0, 6))
        ttk.Button(row_actions, text="设专属目标分", style="Compact.TButton", command=self._set_target_selected).pack(side="left", padx=(0, 6))
        ttk.Button(row_actions, text="重命名备注", style="Compact.TButton", command=self._rename_selected).pack(side="left", padx=(0, 6))
        ttk.Button(row_actions, text="删除账号", style="Danger.TButton", command=self._delete_selected).pack(side="left")
        ttk.Button(row_actions, text="打开独立管理弹窗", style="Compact.TButton", command=app._open_cookie_manager).pack(side="right")

        # Card 2: Active Credential Editor & Quick Import
        auth_card = CardFrame(self, p, padding=(14, 12))
        auth_card.pack(fill="x")
        self._cards.append(auth_card)

        ttk.Label(auth_card.inner, text="当前账号凭证与快捷导入", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        grid = ttk.Frame(auth_card.inner, style="Card.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        app.var_music_u = tk.StringVar()
        app.var_csrf = tk.StringVar()
        app.var_raw_cookie = tk.StringVar()
        app.var_auto_refresh = tk.BooleanVar(value=False)

        ttk.Label(grid, text="MUSIC_U:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 10))
        app.entry_music_u = ttk.Entry(grid, textvariable=app.var_music_u, show="*")
        app.entry_music_u.grid(row=0, column=1, sticky="ew", pady=4)
        app.btn_toggle_u = ttk.Button(grid, text="显示", width=6, style="Compact.TButton", command=app._toggle_music_u)
        app.btn_toggle_u.grid(row=0, column=2, padx=(6, 0), pady=4)

        ttk.Label(grid, text="__csrf:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 10))
        app.entry_csrf = ttk.Entry(grid, textvariable=app.var_csrf, show="*")
        app.entry_csrf.grid(row=1, column=1, sticky="ew", pady=4)
        app.btn_toggle_csrf = ttk.Button(grid, text="显示", width=6, style="Compact.TButton", command=app._toggle_csrf)
        app.btn_toggle_csrf.grid(row=1, column=2, padx=(6, 0), pady=4)

        ttk.Label(grid, text="粘贴完整 Cookie:", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 10))
        ttk.Entry(grid, textvariable=app.var_raw_cookie).grid(row=2, column=1, sticky="ew", pady=4)
        cbtns = ttk.Frame(grid, style="Card.TFrame")
        cbtns.grid(row=2, column=2, padx=(6, 0), pady=4)
        ttk.Button(cbtns, text="解析", style="Compact.TButton", command=app._parse_cookie_action).pack(side="left", padx=(0, 4))
        ttk.Button(cbtns, text="剪贴板填入", style="Compact.TButton", command=app._fill_cookie_from_clipboard).pack(side="left")

        bottom_row = ttk.Frame(auth_card.inner, style="Card.TFrame")
        bottom_row.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(
            bottom_row,
            text="每次执行任务前自动尝试续期登录态 (auto_refresh)",
            variable=app.var_auto_refresh,
            style="Card.TCheckbutton",
        ).pack(side="left")
        ttk.Button(
            bottom_row,
            text="保存凭证与配置",
            style="Accent.TButton",
            command=app._save_settings_action,
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            bottom_row,
            text="打开网易云官网",
            style="Compact.TButton",
            command=lambda: webbrowser.open("https://music.163.com/"),
        ).pack(side="right")

        self.refresh_table()

    def _selected_id(self) -> str | None:
        sel = self.app.accounts_tree.selection()
        return str(sel[0]) if sel else None

    def refresh_table(self, select_id: str | None = None) -> None:
        tree = self.app.accounts_tree
        prev = select_id or self._selected_id()
        for item in tree.get_children():
            tree.delete(item)
        active = get_active_account(self.app.cfg)
        active_id = active.id if active else ""
        if not self.app.cfg.accounts:
            self._empty_panel.place(relx=0.0, rely=0.14, relwidth=0.96, relheight=0.82)
            self._empty_panel.lift()
            return
        self._empty_panel.place_forget()
        global_target = float(self.app.cfg.strategy.target_period_score)
        for acc in self.app.cfg.accounts:
            tgt_text = (
                f"{acc.target_period_score:g}"
                if (acc.target_period_score is not None and acc.target_period_score > 0)
                else f"继承({global_target:g})"
            )
            tree.insert(
                "",
                "end",
                iid=acc.id,
                values=(
                    "● 当前" if acc.id == active_id else "",
                    "启用" if getattr(acc, "enabled", True) else "暂停",
                    acc.name,
                    acc.user_id or "-",
                    acc.nickname or "-",
                    tgt_text,
                    mask_secret(acc.music_u),
                    self._statuses.get(acc.id, "未检测"),
                    acc.updated_at or "-",
                ),
            )
        target = (
            prev
            if (prev and tree.exists(prev))
            else (active_id if (active_id and tree.exists(active_id)) else None)
        )
        if target:
            tree.selection_set(target)
            tree.see(target)

    def _switch_selected(self) -> None:
        if self.app._running:
            self.app.show_toast("任务运行中，暂不可切换账号", tone="warning")
            return
        acc_id = self._selected_id()
        if not acc_id:
            self.app.show_toast("请先在列表中选择一个账号", tone="warning")
            return
        self.app._switch_active_account(acc_id)
        self.refresh_table(select_id=acc_id)

    def _on_new_account(self, name: str, music_u: str, csrf: str, account) -> None:
        acc = upsert_cookie_account(
            self.app.cfg,
            music_u=music_u,
            csrf=csrf,
            name=name,
            user_id=account.user_id if account else "",
            nickname=account.nickname if account else "",
            set_active=True,
        )
        if account is not None:
            self._statuses[acc.id] = "有效 ✓"
        save_app_config(self.app.cfg)
        self.app._apply_active_account_to_ui(acc, reset_cards=True)
        self.refresh_table(select_id=acc.id)
        self.app.show_toast(f"已添加并切换到账号：{acc.name}", tone="success")

    def _add_via_browser(self) -> None:
        if self.app._running:
            return
        remark = simpledialog.askstring(
            "添加账号备注（可选）",
            "可输入备注名（留空默认使用网易云昵称）：",
            parent=self.app.root,
        )
        if remark is None:
            return
        remark = remark.strip()
        CookieLoginDialog(
            self.app.root,
            self.app.cfg,
            persist_to_config=False,
            account_name=remark,
            palette=self.app.palette,
            on_success=lambda u, c, acc, show_popup=True: self._on_new_account(remark, u, c, acc),
        )

    def _add_via_paste(self) -> None:
        if self.app._running:
            return
        _PasteCookieAccountDialog(self.app.root, self.app.cfg, on_added=self._on_new_account, palette=self.app.palette)

    def _toggle_enabled_selected(self) -> None:
        acc_id = self._selected_id()
        if not acc_id:
            self.app.show_toast("请先选择一个账号", tone="warning")
            return
        acc = find_cookie_account(self.app.cfg, acc_id)
        if acc is None:
            return
        acc.enabled = not getattr(acc, "enabled", True)
        save_app_config(self.app.cfg)
        self.refresh_table(select_id=acc.id)
        state_lbl = "启用" if acc.enabled else "暂停"
        self.app.show_toast(f"账号「{acc.name}」批量任务已设为：{state_lbl}", tone="success")

    def _set_target_selected(self) -> None:
        acc_id = self._selected_id()
        if not acc_id:
            self.app.show_toast("请先选择一个账号", tone="warning")
            return
        acc = find_cookie_account(self.app.cfg, acc_id)
        if acc is None:
            return
        cur_val = f"{acc.target_period_score:g}" if acc.target_period_score else ""
        raw = simpledialog.askstring(
            "设置账号专属目标分数",
            f"为账号「{acc.name}」设置本期专属目标分数（留空表示继承全局默认 {self.app.cfg.strategy.target_period_score:g} 分）：",
            initialvalue=cur_val,
            parent=self.app.root,
        )
        if raw is None:
            return
        cleaned = raw.strip()
        if not cleaned:
            acc.target_period_score = None
            toast_msg = f"账号「{acc.name}」已恢复继承全局目标分"
        else:
            try:
                val = float(cleaned)
                if val <= 0:
                    raise ValueError("必须大于 0")
            except ValueError:
                messagebox.showwarning("输入无效", "请输入大于 0 的数字，或留空继承全局默认。", parent=self.app.root)
                return
            acc.target_period_score = val
            toast_msg = f"账号「{acc.name}」专属目标分已设为 {val:g}"
        save_app_config(self.app.cfg)
        self.refresh_table(select_id=acc.id)
        self.app._refresh_calendar_view()
        self.app._refresh_dashboard_cards()
        self.app.show_toast(toast_msg, tone="success")

    def _rename_selected(self) -> None:
        acc_id = self._selected_id()
        if not acc_id:
            self.app.show_toast("请先选择要重命名的账号", tone="warning")
            return
        acc = find_cookie_account(self.app.cfg, acc_id)
        if acc is None:
            return
        new_name = simpledialog.askstring(
            "重命名备注",
            f"请输入账号「{acc.name}」的新备注名：",
            initialvalue=acc.name,
            parent=self.app.root,
        )
        if new_name is None:
            return
        try:
            rename_cookie_account(self.app.cfg, acc.id, new_name)
        except ValueError as exc:
            messagebox.showwarning("提示", str(exc), parent=self.app.root)
            return
        save_app_config(self.app.cfg)
        self.app._refresh_header_account_switcher()
        self.refresh_table(select_id=acc.id)
        self.app.show_toast(f"已重命名为：{acc.name}", tone="success")

    def _delete_selected(self) -> None:
        if self.app._running:
            self.app.show_toast("任务运行中，暂不可删除账号", tone="warning")
            return
        acc_id = self._selected_id()
        if not acc_id:
            self.app.show_toast("请先选择要删除的账号", tone="warning")
            return
        acc = find_cookie_account(self.app.cfg, acc_id)
        if acc is None:
            return
        if not messagebox.askyesno(
            "确认删除",
            f"确定删除保存的账号「{acc.name}」吗？\n（仅移除本地 Cookie 记录，不影响网易云账号本身及历史评定记录）",
            parent=self.app.root,
        ):
            return
        delete_cookie_account(self.app.cfg, acc.id)
        self._statuses.pop(acc.id, None)
        save_app_config(self.app.cfg)
        active = get_active_account(self.app.cfg)
        self.app._apply_active_account_to_ui(active, reset_cards=True)
        self.refresh_table(select_id=active.id if active else None)
        self.app.show_toast(f"已删除账号：{acc.name}", tone="info")

    def _check_all_async(self) -> None:
        if self._checking or not self.app.cfg.accounts:
            if not self.app.cfg.accounts:
                self.app.show_toast("暂无可检测的账号", tone="warning")
            return
        self._checking = True
        self.check_all_btn.config(state="disabled")
        self.app.accounts_hint_var.set("正在并发检测账号有效性...")
        snapshot = [CookieAccount(**vars(a)) for a in self.app.cfg.accounts]
        api_cfg = self.app.cfg.api

        def _worker() -> None:
            results: list[tuple[str, str, str, str]] = []
            total = len(snapshot)

            def _one(acc: CookieAccount) -> tuple[str, str, str, str]:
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

            done = 0
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = [pool.submit(_one, acc) for acc in snapshot]
                for fut in as_completed(futs):
                    aid, st, uid, nick = fut.result()
                    results.append((aid, st, uid, nick))
                    done += 1

                    def _stream(a_id: str = aid, s_val: str = st, d: int = done) -> None:
                        self._statuses[a_id] = s_val
                        if self.app.accounts_tree.exists(a_id):
                            self.app.accounts_tree.set(a_id, "status", s_val)
                        self.app.accounts_hint_var.set(f"正在并发检测 {d}/{total}...")

                    self.app._dispatch(_stream)

            def _done() -> None:
                dirty = False
                for aid, st, uid, nick in results:
                    self._statuses[aid] = st
                    target = find_cookie_account(self.app.cfg, aid)
                    if target is not None and (uid or nick):
                        if uid and target.user_id != uid:
                            target.user_id = uid
                            dirty = True
                        if nick and target.nickname != nick:
                            target.nickname = nick
                            dirty = True
                            if target.name == "默认账号" or target.name.startswith("账号 "):
                                target.name = nick
                if dirty and not self.app.cfg.env_auth_overrides:
                    save_app_config(self.app.cfg)
                    self.app._refresh_header_account_switcher()
                self._checking = False
                self.check_all_btn.config(state="normal")
                self.refresh_table()
                ok_cnt = sum(1 for _, st, _, _ in results if st.startswith("有效"))
                self.app.accounts_hint_var.set(f"检测完成：{ok_cnt}/{total} 个账号有效")
                self.app.show_toast(f"账号检测完成：{ok_cnt}/{total} 个有效", tone="success" if ok_cnt == total else "warning")

            self.app._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        self._table_wrap.configure(bg=palette.border)
        self._empty_panel.apply_theme(palette)
