"""Page 7: 诊断中心 (Diagnostics) — read-only health check, recovery, and redacted API inspect."""

from __future__ import annotations

import json
import logging
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import TYPE_CHECKING

from ...config import resolve_account_scope
from ...storage import StorageError
from ..lifecycle import open_directory
from ..theme import MONO_FAMILY, ThemePalette
from ..widgets import CardFrame, StatusBadge

if TYPE_CHECKING:
    from ..app import NcmpGuiApp

logger = logging.getLogger("ncmp_auto.gui")


class DiagnosticsPage(ttk.Frame):
    """Read-only health diagnostics, backup recovery controls, and sanitized API JSON inspector."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []
        self._status_badges: dict[str, StatusBadge] = {}

        # Card 1: Local storage & runtime health (read-only, never prints credentials)
        health_card = CardFrame(self, p, padding=(14, 12))
        health_card.pack(fill="x", pady=(0, 12))
        self._cards.append(health_card)

        hdr = ttk.Frame(health_card.inner, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 8))
        ttk.Label(hdr, text="本地存储与运行健康检查（只读，不读取明文凭证）", style="CardTitle.TLabel").pack(side="left")
        ttk.Button(hdr, text="刷新健康检查", style="Compact.TButton", command=self.refresh_health).pack(side="right")

        items_grid = ttk.Frame(health_card.inner, style="Card.TFrame")
        items_grid.pack(fill="x", pady=(0, 10))
        items_grid.columnconfigure(2, weight=1)

        self._health_vars: dict[str, tk.StringVar] = {}
        self._health_desc_vars: dict[str, tk.StringVar] = {}
        for row_idx, (key, title) in enumerate(
            (
                ("config", "配置文件"),
                ("state", "状态文件 state.json"),
                ("backup", "滚动备份 state.json.bak"),
                ("history", "历史记录 history.jsonl"),
                ("lock", "进程互斥锁 ncmp_run.lock"),
                ("cooldown", "风控冷却保护"),
            )
        ):
            ttk.Label(items_grid, text=title, style="CardSub.TLabel", width=24).grid(row=row_idx, column=0, sticky="w", pady=3)
            b_var = tk.StringVar(value="待检查")
            d_var = tk.StringVar(value="-")
            badge = StatusBadge(items_grid, p, textvariable=b_var, tone="neutral", padx=8, pady=2)
            badge.grid(row=row_idx, column=1, sticky="w", padx=(0, 12), pady=3)
            ttk.Label(items_grid, textvariable=d_var, style="CardMuted.TLabel").grid(row=row_idx, column=2, sticky="w", pady=3)
            self._health_vars[key] = b_var
            self._health_desc_vars[key] = d_var
            self._status_badges[key] = badge

        act_row = ttk.Frame(health_card.inner, style="Card.TFrame")
        act_row.pack(fill="x")
        self.recover_btn = ttk.Button(
            act_row,
            text="从备份恢复 state.json",
            style="Compact.TButton",
            command=self._recover_from_backup_action,
        )
        self.recover_btn.pack(side="left", padx=(0, 8))
        ttk.Button(act_row, text="执行离线模拟自检", style="Compact.TButton", command=app._start_offline_sim_async).pack(side="left", padx=(0, 8))
        ttk.Button(act_row, text="打开数据目录", style="Compact.TButton", command=lambda: open_directory(Path(app.cfg.storage.data_dir))).pack(side="right", padx=(6, 0))
        ttk.Button(act_row, text="打开日志目录", style="Compact.TButton", command=lambda: open_directory(Path(app.cfg.logging.log_dir))).pack(side="right")

        # Card 2: API raw JSON inspector (sanitized)
        inspect_card = CardFrame(self, p, padding=(14, 12))
        inspect_card.pack(fill="both", expand=True)
        self._cards.append(inspect_card)

        top = ttk.Frame(inspect_card.inner, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="接口返回排障（自动脱敏）", style="CardTitle.TLabel").pack(side="left", padx=(0, 12))

        app.inspect_target_var = tk.StringVar(value="每日基础任务 (daily/task/get)")
        app.inspect_target_combo = ttk.Combobox(
            top,
            textvariable=app.inspect_target_var,
            values=[
                "每日基础任务 (daily/task/get)",
                "额外待评列表 (extra/work/list)",
                "合伙人周期主页 (partner/home/get)",
            ],
            state="readonly",
            width=30,
        )
        app.inspect_target_combo.pack(side="left", padx=(0, 8))

        app.inspect_btn = ttk.Button(top, text="拉取脱敏 JSON", command=app._inspect_async, style="Accent.TButton")
        app.inspect_btn.pack(side="left", padx=(0, 8))
        ttk.Button(top, text="复制 JSON", style="Compact.TButton", command=app._copy_inspect_json).pack(side="left")

        json_wrap = tk.Frame(inspect_card.inner, bg=p.border, bd=0)
        json_wrap.pack(fill="both", expand=True)
        self._json_wrap = json_wrap

        app.inspect_text = ScrolledText(
            json_wrap,
            wrap="none",
            state="disabled",
            font=(MONO_FAMILY, 9),
            bg=p.bg_input,
            fg=p.text_primary,
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=6,
        )
        app.inspect_text.pack(fill="both", expand=True, padx=1, pady=1)
        app.inspect_text.config(state="normal")
        app.inspect_text.insert("1.0", "尚未拉取接口数据。选择目标接口后点击“拉取脱敏 JSON”（敏感字段自动脱敏）。")
        app.inspect_text.config(state="disabled")

        self.refresh_health()

    def _set_item(self, key: str, tone: str, label: str, desc: str) -> None:
        self._health_vars[key].set(label)
        self._health_desc_vars[key].set(desc)
        self._status_badges[key].set_tone(tone, self.app.palette)

    def refresh_health(self) -> None:
        app = self.app
        cfg_path = app.cfg.config_path
        if cfg_path.is_file():
            self._set_item("config", "success", "已存在", f"路径：{cfg_path.name}（未读取明文内容）")
        else:
            self._set_item("config", "warning", "未创建", f"将在首次保存后创建：{cfg_path.name}")

        # state.json check
        backup_ok = app.store.has_valid_backup()
        state_path = app.store.state_path
        if not state_path.exists():
            self._set_item("state", "neutral", "尚未生成", "首次运行后自动创建")
        else:
            try:
                st = app.store.load_state()
                acc_cnt = len(st.get("accounts", {})) if isinstance(st.get("accounts"), dict) else 0
                self._set_item("state", "success", "正常", f"已记录 {acc_cnt} 个账号状态")
            except StorageError as exc:
                self._set_item("state", "danger", "异常", str(exc)[:100])

        # backup check
        if backup_ok:
            self._set_item("backup", "success", "可用", "检测到有效的 state.json.bak 滚动备份")
            self.recover_btn.config(state="normal")
        else:
            self._set_item("backup", "neutral", "暂无", "暂无有效备份文件")
            self.recover_btn.config(state="disabled")

        # history check
        hist_path = app.store.history_path
        if hist_path.is_file():
            try:
                recs = app.store.load_records()
                dry_n = sum(1 for r in recs if r.dry_run)
                self._set_item("history", "success", f"{len(recs)} 条", f"正式 {len(recs) - dry_n} / 演练 {dry_n}")
            except Exception as exc:
                self._set_item("history", "danger", "读取异常", str(exc)[:100])
        else:
            self._set_item("history", "neutral", "0 条", "尚未产生历史记录")

        # lock check (reads sibling metadata file written by TaskRunLock; never blocks Windows byte locks)
        info_path = app.store.data_dir / "ncmp_run.lock.info"
        lock_info: dict[str, object] | None = None
        if info_path.is_file():
            try:
                raw = json.loads(info_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw:
                    lock_info = raw
            except Exception:
                lock_info = None
        if lock_info:
            self._set_item(
                "lock",
                "warning",
                "锁定中",
                f"PID={lock_info.get('pid', '?')} · 入口={lock_info.get('entry', '?')} · 时间={lock_info.get('started_at_cst', '?')}",
            )
        else:
            self._set_item("lock", "success", "空闲", "无其他本地任务占用互斥锁")

        # cooldown check
        try:
            scope = resolve_account_scope(app.cfg)
            cd = app.store.get_active_risk_cooldown(scope.record_user_id, strict_empty=scope.strict_empty)
        except Exception:
            cd = None
        if cd is not None:
            _uid, until_cst, reason = cd
            self._set_item("cooldown", "danger", "冷却中", f"至 {until_cst} (UTC+8) · {reason}")
        else:
            self._set_item("cooldown", "success", "正常", "当前无风控冷却限制")

    def _recover_from_backup_action(self) -> None:
        app = self.app
        if not app.store.has_valid_backup():
            messagebox.showwarning("无可用备份", "未检测到有效的 state.json.bak 备份文件。", parent=app.root)
            return
        if not messagebox.askyesno(
            "确认恢复备份",
            "确定要归档当前 state.json 并从 state.json.bak 恢复吗？\n（原文件将被归档为 state.json.corrupt.*，不会直接丢弃）",
            parent=app.root,
        ):
            return
        try:
            archived = app.store.recover_state_from_backup()
            app._state_blocked = False
            app._set_state_banner(visible=False)
            app._refresh_stats_view(force=True)
            self.refresh_health()
            logger.warning("已在诊断中心从备份恢复 state.json，原文件归档为: %s", archived)
            app.show_toast("已从备份恢复 state.json", tone="success")
        except Exception as exc:
            messagebox.showerror("恢复失败", str(exc), parent=app.root)

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        for badge in self._status_badges.values():
            badge.apply_theme(palette)
        self._json_wrap.configure(bg=palette.border)
        self.app.inspect_text.configure(bg=palette.bg_input, fg=palette.text_primary)
