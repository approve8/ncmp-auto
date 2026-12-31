"""Page 6: 定时任务 (Schedule) — Windows logon autostart and daily Task Scheduler management."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING

from ...scheduler import (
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
from ..lifecycle import open_directory
from ..theme import ThemePalette
from ..widgets import CardFrame

if TYPE_CHECKING:
    from ..app import NcmpGuiApp

logger = logging.getLogger("ncmp_auto.gui")


class SchedulePage(ttk.Frame):
    """Windows logon autostart (HKCU Run) and daily Task Scheduler control page."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []

        # Card 1: Logon autostart
        auto_card = CardFrame(self, p, padding=(16, 14))
        auto_card.pack(fill="x", pady=(0, 12))
        self._cards.append(auto_card)

        ttk.Label(auto_card.inner, text="开机自启动（Windows 登录自动运行 · 无需管理员权限）", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        grid1 = ttk.Frame(auto_card.inner, style="Card.TFrame")
        grid1.pack(fill="x")
        grid1.columnconfigure(1, weight=1)

        app.var_autostart_state = tk.StringVar(value="点击“刷新状态”查看")
        app.var_autostart_mode = tk.StringVar(value="gui")
        app.var_autostart_delay = tk.StringVar(value="25")
        app.var_autostart_all_accounts = tk.BooleanVar(value=False)

        ttk.Label(grid1, text="当前状态:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=3, padx=(0, 10))
        ttk.Label(grid1, textvariable=app.var_autostart_state, style="CardBody.TLabel").grid(row=0, column=1, columnspan=3, sticky="w", pady=3)

        mode_row = ttk.Frame(grid1, style="Card.TFrame")
        mode_row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 4))
        ttk.Radiobutton(
            mode_row,
            text="打开窗口自动评分，正常完成后自动关闭",
            value="gui",
            variable=app.var_autostart_mode,
            style="Card.TRadiobutton",
        ).pack(side="left", padx=(0, 18))
        ttk.Radiobutton(
            mode_row,
            text="纯后台静默运行，不弹窗口，完成后自动退出",
            value="silent",
            variable=app.var_autostart_mode,
            style="Card.TRadiobutton",
        ).pack(side="left")

        delay_row = ttk.Frame(grid1, style="Card.TFrame")
        delay_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(4, 6))
        ttk.Label(delay_row, text="开机等待联网 (秒):", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        ttk.Entry(delay_row, textvariable=app.var_autostart_delay, width=8).pack(side="left")
        ttk.Label(
            delay_row,
            text="（建议 20~40 秒等待 Wi-Fi 就绪；异常/风控时窗口将保留提醒，不会自动关闭）",
            style="CardMuted.TLabel",
        ).pack(side="left", padx=(10, 0))

        ttk.Checkbutton(
            grid1,
            text="开机自启时顺序评定全部已保存账号 (--all-accounts)",
            variable=app.var_autostart_all_accounts,
            style="Card.TCheckbutton",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 10))

        auto_btns = ttk.Frame(grid1, style="Card.TFrame")
        auto_btns.grid(row=4, column=0, columnspan=4, sticky="ew")
        app.autostart_enable_btn = ttk.Button(
            auto_btns,
            text="一键开启 / 更新开机自启",
            command=self.enable_autostart_async,
            style="Accent.TButton",
        )
        app.autostart_enable_btn.pack(side="left", padx=(0, 8))
        app.autostart_disable_btn = ttk.Button(
            auto_btns,
            text="关闭开机自启",
            command=self.disable_autostart_async,
        )
        app.autostart_disable_btn.pack(side="left")

        # Card 2: Daily Task Scheduler
        sched_card = CardFrame(self, p, padding=(16, 14))
        sched_card.pack(fill="x", pady=(0, 12))
        self._cards.append(sched_card)

        ttk.Label(sched_card.inner, text="每日定时运行（Windows 任务计划程序 · 无需管理员权限）", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        grid2 = ttk.Frame(sched_card.inner, style="Card.TFrame")
        grid2.pack(fill="x")
        grid2.columnconfigure(1, weight=1)
        grid2.columnconfigure(3, weight=1)

        app.var_sched_state = tk.StringVar(value="点击“刷新状态”查看")
        app.var_sched_next = tk.StringVar(value="暂无数据")
        app.var_sched_last = tk.StringVar(value="暂无数据")
        app.var_sched_exe = tk.StringVar(value=str(resolve_silent_python()))

        ttk.Label(grid2, text="任务状态:", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=3, padx=(0, 10))
        ttk.Label(grid2, textvariable=app.var_sched_state, style="CardBody.TLabel").grid(row=0, column=1, columnspan=3, sticky="w", pady=3)
        ttk.Label(grid2, text="下次运行:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=3, padx=(0, 10))
        ttk.Label(grid2, textvariable=app.var_sched_next, style="CardSub.TLabel").grid(row=1, column=1, sticky="w", pady=3)
        ttk.Label(grid2, text="上次运行:", style="CardSub.TLabel").grid(row=1, column=2, sticky="w", pady=3, padx=(12, 10))
        ttk.Label(grid2, textvariable=app.var_sched_last, style="CardSub.TLabel").grid(row=1, column=3, sticky="w", pady=3)

        app.var_sched_hour = tk.IntVar(value=9)
        app.var_sched_minute = tk.IntVar(value=30)
        app.var_sched_jitter = tk.StringVar(value="300")
        app.var_sched_catchup = tk.BooleanVar(value=True)
        app.var_sched_all_accounts = tk.BooleanVar(value=False)

        time_row = ttk.Frame(grid2, style="Card.TFrame")
        time_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(10, 6))
        ttk.Label(time_row, text="每日时间:", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        ttk.Spinbox(time_row, from_=0, to=23, textvariable=app.var_sched_hour, width=5, format="%02.0f").pack(side="left")
        ttk.Label(time_row, text=" : ", style="CardTitle.TLabel").pack(side="left")
        ttk.Spinbox(time_row, from_=0, to=59, textvariable=app.var_sched_minute, width=5, format="%02.0f").pack(side="left")
        ttk.Label(time_row, text="  启动抖动 (秒):", style="CardSub.TLabel").pack(side="left", padx=(16, 8))
        ttk.Entry(time_row, textvariable=app.var_sched_jitter, width=8).pack(side="left")
        ttk.Label(time_row, text="（0~N 秒随机延迟）", style="CardMuted.TLabel").pack(side="left", padx=(6, 0))

        ttk.Checkbutton(
            grid2,
            text="错过计划时间时开机自动补跑（推荐开启，仅联网时触发，用电池亦可运行）",
            variable=app.var_sched_catchup,
            style="Card.TCheckbutton",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 3))
        ttk.Checkbutton(
            grid2,
            text="定时任务顺序评定全部已保存账号 (--all-accounts)",
            variable=app.var_sched_all_accounts,
            style="Card.TCheckbutton",
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(0, 6))

        ttk.Label(
            grid2,
            text="后台静默执行程序: " + str(resolve_silent_python()),
            style="CardMuted.TLabel",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, 0))

        # Action bar
        act_bar = ttk.Frame(self, style="App.TFrame")
        act_bar.pack(fill="x")
        app.sched_enable_btn = ttk.Button(
            act_bar,
            text="一键开启 / 更新每日定时",
            command=self.enable_schedule_async,
            style="Accent.TButton",
        )
        app.sched_enable_btn.pack(side="left", padx=(0, 8))
        app.sched_disable_btn = ttk.Button(act_bar, text="关闭定时运行", command=self.disable_schedule_async)
        app.sched_disable_btn.pack(side="left", padx=(0, 8))
        app.sched_refresh_btn = ttk.Button(act_bar, text="刷新状态", command=self.refresh_schedule_async)
        app.sched_refresh_btn.pack(side="left")

        ttk.Button(act_bar, text="打开系统任务计划程序", command=self._open_task_scheduler_ui).pack(side="right", padx=(6, 0))
        ttk.Button(act_bar, text="打开日志目录", command=lambda: open_directory(Path(app.cfg.logging.log_dir))).pack(side="right")

    @staticmethod
    def _is_stale_project_path(cmd_text: str) -> bool:
        raw = (cmd_text or "").strip()
        if not raw:
            return False
        cur_dir = os.path.normcase(str(default_project_dir().resolve()))
        lower_raw = raw.lower()
        if any(tok in lower_raw for tok in ("main.py", "gui.pyw", "ncmp-auto.exe")):
            return cur_dir not in os.path.normcase(raw)
        return False

    def apply_autostart_status(self, st: AutostartStatus) -> None:
        app = self.app
        if not st.enabled:
            app.var_autostart_state.set("未开启")
            return
        if st.mode == "silent":
            text = f"已开启（后台静默运行，等待 {st.delay_sec}s，完成后自动退出）"
        else:
            close_text = "完成后自动关闭" if st.auto_close else "完成后保留窗口"
            text = f"已开启（打开窗口自动评分，等待 {st.delay_sec}s，{close_text}）"
        if st.all_accounts:
            text += " · 全部账号"
        if self._is_stale_project_path(st.command):
            text += "  ⚠️ 目录已变更，请点击下方按钮更新路径"
        app.var_autostart_state.set(text)
        app.var_autostart_mode.set(st.mode or "gui")
        app.var_autostart_delay.set(str(st.delay_sec))
        app.var_autostart_all_accounts.set(st.all_accounts)

    def apply_schedule_status(self, st: ScheduleStatus) -> None:
        app = self.app
        if not st.installed:
            app.var_sched_state.set(st.status_text or "未开启")
            app.var_sched_next.set("暂无数据")
            app.var_sched_last.set("暂无数据")
            app.var_sched_exe.set(str(resolve_silent_python()))
            if hasattr(app, "card_next_run_var"):
                app.card_next_run_var.set("暂无数据")
                app.card_next_run_sub_var.set("定时任务未开启")
            return

        time_label = st.daily_time or f"{app.var_sched_hour.get():02d}:{app.var_sched_minute.get():02d}"
        state_desc = (
            f"已开启（每日 {time_label} 自动静默运行 · {st.status_text}）"
            if st.enabled
            else f"已禁用（{st.status_text}）"
        )
        if st.all_accounts:
            state_desc += " · 全部账号"
        if self._is_stale_project_path(f"{st.command} {st.arguments}"):
            state_desc += "  ⚠️ 目录已变更，请点击下方按钮更新路径"
        app.var_sched_state.set(state_desc)
        app.var_sched_next.set(st.next_run or "暂无数据")
        last_parts = [p for p in (st.last_run, f"返回码 {st.last_result}" if st.last_result else "") if p]
        app.var_sched_last.set("  |  ".join(last_parts) if last_parts else "暂无数据")
        if st.command:
            app.var_sched_exe.set(st.command)
        if st.daily_time and ":" in st.daily_time:
            try:
                hh, mm = validate_daily_time(st.daily_time)
                app.var_sched_hour.set(hh)
                app.var_sched_minute.set(mm)
            except ValueError:
                pass
        app.var_sched_jitter.set(str(st.jitter_sec))
        app.var_sched_catchup.set(st.catch_up_missed)
        app.var_sched_all_accounts.set(st.all_accounts)

        if hasattr(app, "card_next_run_var"):
            if st.enabled:
                app.card_next_run_var.set(st.next_run or f"每日 {time_label}")
                app.card_next_run_sub_var.set(f"抖动 0~{st.jitter_sec}s" + (" · 全部账号" if st.all_accounts else ""))
            else:
                app.card_next_run_var.set("已禁用")
                app.card_next_run_sub_var.set("可在定时任务页重新开启")

    def refresh_schedule_async(self, silent: bool = False) -> None:
        def _worker() -> None:
            try:
                auto_st = query_autostart()
            except Exception:
                auto_st = AutostartStatus(enabled=False)
            try:
                st = query_daily_task()
            except Exception as exc:
                if not silent:
                    self.app._dispatch(lambda e=str(exc): messagebox.showerror("查询失败", e, parent=self.app.root))
                return
            self.app._dispatch(lambda a=auto_st, s=st: (self.apply_autostart_status(a), self.apply_schedule_status(s)))

        threading.Thread(target=_worker, daemon=True).start()

    def enable_autostart_async(self) -> None:
        app = self.app
        mode = app.var_autostart_mode.get() or "gui"
        try:
            delay_sec = max(0, int(float(app.var_autostart_delay.get().strip() or "0")))
        except ValueError:
            messagebox.showerror("参数错误", "开机等待联网秒数必须为非负整数。", parent=app.root)
            return

        if not (app.var_music_u.get().strip() or app.cfg.auth.music_u):
            if not messagebox.askyesno(
                "尚未配置 Cookie",
                "检测到当前还没有保存 MUSIC_U 登录凭证。\n建议先点击右上角「一键提取 Cookie」完成登录。\n\n是否仍先开启开机自启动？",
                parent=app.root,
            ):
                return

        all_acc = bool(app.var_autostart_all_accounts.get())
        app.autostart_enable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                cfg_arg = (
                    app.cfg.config_path
                    if app.cfg.config_path.resolve() != (default_project_dir() / "config" / "setting.yaml").resolve()
                    else None
                )
                st = enable_autostart(
                    mode=mode,
                    delay_sec=delay_sec,
                    auto_close=True,
                    all_accounts=all_acc,
                    config_path=cfg_arg,
                )
            except (SchedulerError, ValueError) as exc:
                app._dispatch(
                    lambda e=str(exc): (
                        app.autostart_enable_btn.config(state="normal"),
                        logger.error("开启开机自启动失败: %s", e),
                        messagebox.showerror("开启失败", e, parent=app.root),
                    )
                )
                return

            def _done() -> None:
                app.autostart_enable_btn.config(state="normal")
                self.apply_autostart_status(st)
                desc = "打开窗口自动评分并在完成后自动关闭" if mode == "gui" else "纯后台静默运行并在完成后自动退出"
                logger.info("已开启 Windows 开机自启动: %s (等待 %d 秒)", desc, delay_sec)
                app.show_toast("已开启开机自启动", tone="success")
                messagebox.showinfo(
                    "开启成功",
                    f"已开启开机自启动！\n\n模式：{desc}\n开机等待联网：{delay_sec} 秒\n（可在 Windows 任务管理器 → 启动应用中查看）",
                    parent=app.root,
                )

            app._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def disable_autostart_async(self) -> None:
        app = self.app
        app.autostart_disable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                removed = disable_autostart()
                st = query_autostart()
            except SchedulerError as exc:
                app._dispatch(
                    lambda e=str(exc): (
                        app.autostart_disable_btn.config(state="normal"),
                        logger.error("关闭开机自启动失败: %s", e),
                        messagebox.showerror("关闭失败", e, parent=app.root),
                    )
                )
                return

            def _done() -> None:
                app.autostart_disable_btn.config(state="normal")
                self.apply_autostart_status(st)
                if removed:
                    logger.info("已关闭 Windows 开机自启动")
                    app.show_toast("已关闭开机自启动", tone="info")
                else:
                    app.show_toast("当前并未开启开机自启动", tone="neutral")

            app._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def enable_schedule_async(self) -> None:
        app = self.app
        try:
            hh = int(app.var_sched_hour.get())
            mm = int(app.var_sched_minute.get())
            daily_time = f"{hh:02d}:{mm:02d}"
            validate_daily_time(daily_time)
            jitter = max(0, int(float(app.var_sched_jitter.get().strip() or "0")))
        except ValueError as exc:
            messagebox.showerror("参数错误", f"请检查时间或抖动秒数：{exc}", parent=app.root)
            return

        if not (app.var_music_u.get().strip() or app.cfg.auth.music_u):
            if not messagebox.askyesno(
                "尚未配置 Cookie",
                "检测到当前还没有保存 MUSIC_U 登录凭证。\n建议先点击右上角「一键提取 Cookie」完成登录。\n\n是否仍先开启定时任务？",
                parent=app.root,
            ):
                return

        catch_up = bool(app.var_sched_catchup.get())
        all_acc = bool(app.var_sched_all_accounts.get())
        app.sched_enable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                cfg_arg = (
                    app.cfg.config_path
                    if app.cfg.config_path.resolve() != (default_project_dir() / "config" / "setting.yaml").resolve()
                    else None
                )
                st = install_daily_task(
                    daily_time=daily_time,
                    jitter_sec=jitter,
                    catch_up_missed=catch_up,
                    all_accounts=all_acc,
                    config_path=cfg_arg,
                )
            except SchedulerError as exc:
                app._dispatch(
                    lambda e=str(exc): (
                        app.sched_enable_btn.config(state="normal"),
                        logger.error("开启定时任务失败: %s", e),
                        messagebox.showerror("开启失败", e, parent=app.root),
                    )
                )
                return

            def _done() -> None:
                app.sched_enable_btn.config(state="normal")
                self.apply_schedule_status(st)
                logger.info("已开启 Windows 每日定时任务: 每天 %s (随机抖动 0~%d 秒, 错过补跑=%s)", daily_time, jitter, catch_up)
                app.show_toast(f"已开启每日定时（{daily_time}）", tone="success")
                messagebox.showinfo(
                    "开启成功",
                    f"已成功创建本地定时任务「{st.task_name}」！\n\n"
                    f"执行时间：每天 {daily_time}（+ 0~{jitter} 秒随机抖动）\n"
                    f"错过补跑：{'已开启' if catch_up else '未开启'}\n"
                    f"下次运行：{st.next_run or '请点击刷新查看'}",
                    parent=app.root,
                )

            app._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def disable_schedule_async(self) -> None:
        app = self.app
        app.sched_disable_btn.config(state="disabled")

        def _worker() -> None:
            try:
                removed = remove_daily_task()
                st = query_daily_task()
            except SchedulerError as exc:
                app._dispatch(
                    lambda e=str(exc): (
                        app.sched_disable_btn.config(state="normal"),
                        logger.error("关闭定时任务失败: %s", e),
                        messagebox.showerror("关闭失败", e, parent=app.root),
                    )
                )
                return

            def _done() -> None:
                app.sched_disable_btn.config(state="normal")
                self.apply_schedule_status(st)
                if removed:
                    logger.info("已关闭并删除 Windows 每日定时任务")
                    app.show_toast("已关闭每日定时任务", tone="info")
                else:
                    app.show_toast("当前并未开启定时运行任务", tone="neutral")

            app._dispatch(_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _open_task_scheduler_ui(self) -> None:
        if sys.platform == "win32":
            subprocess.Popen(["mmc.exe", "taskschd.msc"])
        else:
            messagebox.showinfo("提示", "当前仅支持在 Windows 上打开任务计划程序。", parent=self.app.root)

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
