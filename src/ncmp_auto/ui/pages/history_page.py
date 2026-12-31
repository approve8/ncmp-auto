"""Page 5: 历史记录 (History) — date/account/mode filters, live search, pagination, CSV export."""

from __future__ import annotations

import csv
import logging
import sys
import tkinter as tk
from datetime import timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING

from ...storage import EvaluationRecord, format_score_label, now_cst
from ..theme import ThemePalette
from ..widgets import CardFrame, EmptyStatePanel

if TYPE_CHECKING:
    from ..app import NcmpGuiApp

logger = logging.getLogger("ncmp_auto.gui")


def _gui_attr(name: str, fallback):
    mod = sys.modules.get("ncmp_auto.gui")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


class HistoryPage(ttk.Frame):
    """Paginated evaluation history explorer with clear separation of real vs dry-run records."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 16))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []
        self._filtered_rows: list[tuple[EvaluationRecord, str]] = []
        self._page_index = 1
        self._total_pages = 1
        self._row_map: dict[str, tuple[EvaluationRecord, str]] = {}
        self._last_query_sig: tuple[object, ...] | None = None

        # Filter bar card
        filter_card = CardFrame(self, p, padding=(12, 10))
        filter_card.pack(fill="x", pady=(0, 10))
        self._cards.append(filter_card)

        row1 = ttk.Frame(filter_card.inner, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 6))

        ttk.Label(row1, text="日期范围:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.history_date_preset_var = tk.StringVar(value="所选周次")
        self.preset_combo = ttk.Combobox(
            row1,
            textvariable=app.history_date_preset_var,
            values=("全部日期", "今天", "最近 7 天", "最近 30 天", "所选周次", "自定义"),
            state="readonly",
            width=11,
        )
        self.preset_combo.pack(side="left", padx=(0, 8))
        self.preset_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_preset_changed())

        ttk.Label(row1, text="从:", style="CardSub.TLabel").pack(side="left", padx=(0, 3))
        app.history_start_var = tk.StringVar(value="")
        start_entry = ttk.Entry(row1, textvariable=app.history_start_var, width=11)
        start_entry.pack(side="left", padx=(0, 6))
        start_entry.bind("<Return>", lambda _e: self._apply_custom_dates())

        ttk.Label(row1, text="至:", style="CardSub.TLabel").pack(side="left", padx=(0, 3))
        app.history_end_var = tk.StringVar(value="")
        end_entry = ttk.Entry(row1, textvariable=app.history_end_var, width=11)
        end_entry.pack(side="left", padx=(0, 10))
        end_entry.bind("<Return>", lambda _e: self._apply_custom_dates())

        ttk.Label(row1, text="账号:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.history_account_var = tk.StringVar(value="全部账号")
        app.history_account_combo = ttk.Combobox(
            row1,
            textvariable=app.history_account_var,
            values=("全部账号",),
            state="readonly",
            width=16,
        )
        app.history_account_combo.pack(side="left", padx=(0, 8))
        app.history_account_combo.bind("<<ComboboxSelected>>", lambda _e: self._reset_page_and_refresh())

        row2 = ttk.Frame(filter_card.inner, style="Card.TFrame")
        row2.pack(fill="x")

        ttk.Label(row2, text="记录模式:", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.history_mode_var = tk.StringVar(value="全部模式")
        mode_combo = ttk.Combobox(
            row2,
            textvariable=app.history_mode_var,
            values=("全部模式", "仅正式记录", "仅演练记录"),
            state="readonly",
            width=11,
        )
        mode_combo.pack(side="left", padx=(0, 10))
        mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._reset_page_and_refresh())

        ttk.Label(row2, text="搜索 (歌名/昵称/作品ID):", style="CardSub.TLabel").pack(side="left", padx=(0, 4))
        app.stats_search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(row2, textvariable=app.stats_search_var, width=22)
        search_entry.pack(side="left", padx=(0, 10))
        search_entry.bind("<KeyRelease>", app._on_stats_search_changed)

        ttk.Button(row2, text="导出 CSV", style="Accent.TButton", command=self.export_csv_action).pack(side="right", padx=(6, 0))
        ttk.Button(row2, text="重置筛选", style="Compact.TButton", command=self.reset_filters).pack(side="right", padx=(6, 0))
        ttk.Button(row2, text="刷新", style="Compact.TButton", command=lambda: app._refresh_stats_view(force=True)).pack(side="right")

        # Main Table Card
        table_card = CardFrame(self, p, padding=(12, 10))
        table_card.pack(fill="both", expand=True, pady=(0, 10))
        self._cards.append(table_card)

        tbl_hdr = ttk.Frame(table_card.inner, style="Card.TFrame")
        tbl_hdr.pack(fill="x", pady=(0, 6))
        ttk.Label(tbl_hdr, text="评定历史记录（最新在前）", style="CardTitle.TLabel").pack(side="left")
        self._summary_lbl_var = tk.StringVar(value="共 0 条（正式 0 / 演练 0）")
        ttk.Label(tbl_hdr, textvariable=self._summary_lbl_var, style="CardMuted.TLabel").pack(side="right")

        tree_wrap = tk.Frame(table_card.inner, bg=p.border, bd=0)
        tree_wrap.pack(fill="both", expand=True)
        self._tree_wrap = tree_wrap

        tree_inner = ttk.Frame(tree_wrap, style="Card.TFrame")
        tree_inner.pack(fill="both", expand=True, padx=1, pady=1)

        columns = ("time", "kind", "song", "score", "interval", "result", "code", "mode")
        app.history_tree = ttk.Treeview(tree_inner, columns=columns, show="headings", selectmode="browse")
        headings = {
            "time": ("时间 (UTC+8)", 142),
            "kind": ("类型", 56),
            "song": ("歌曲名称", 210),
            "score": ("评分 / 维度", 128),
            "interval": ("间隔", 98),
            "result": ("结果", 64),
            "code": ("回执码", 62),
            "mode": ("模式", 58),
        }
        for col, (title, width) in headings.items():
            app.history_tree.heading(col, text=title)
            app.history_tree.column(col, width=width, anchor="w" if col in {"time", "song"} else "center")

        yscroll = ttk.Scrollbar(tree_inner, orient="vertical", command=app.history_tree.yview)
        app.history_tree.configure(yscrollcommand=yscroll.set)
        app.history_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        app.history_tree.bind("<<TreeviewSelect>>", self._on_row_selected)
        self._configure_row_tags(p)

        self._empty_panel = EmptyStatePanel(
            tree_inner,
            p,
            icon="≡",
            title="暂无符合条件的记录",
            subtitle="可尝试调整日期范围、切换账号/模式或清空搜索关键词。",
        )

        # Pagination bar
        pager = ttk.Frame(table_card.inner, style="Card.TFrame")
        pager.pack(fill="x", pady=(8, 0))

        ttk.Label(pager, text="每页:", style="CardMuted.TLabel").pack(side="left", padx=(0, 4))
        init_size = str(app.prefs.history_page_size)
        app.history_page_size_var = tk.StringVar(value=init_size)
        size_combo = ttk.Combobox(
            pager,
            textvariable=app.history_page_size_var,
            values=("50", "100", "200", "500"),
            state="readonly",
            width=6,
        )
        size_combo.pack(side="left", padx=(0, 12))
        size_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_page_size_changed())

        self.btn_first = ttk.Button(pager, text="首页", style="Compact.TButton", command=lambda: self.go_to_page(1))
        self.btn_first.pack(side="left", padx=(0, 4))
        self.btn_prev = ttk.Button(pager, text="上一页", style="Compact.TButton", command=lambda: self.go_to_page(self._page_index - 1))
        self.btn_prev.pack(side="left", padx=(0, 8))

        self.page_info_var = tk.StringVar(value="第 1 / 1 页")
        ttk.Label(pager, textvariable=self.page_info_var, style="CardSub.TLabel").pack(side="left", padx=(0, 8))

        self.btn_next = ttk.Button(pager, text="下一页", style="Compact.TButton", command=lambda: self.go_to_page(self._page_index + 1))
        self.btn_next.pack(side="left", padx=(0, 4))
        self.btn_last = ttk.Button(pager, text="末页", style="Compact.TButton", command=lambda: self.go_to_page(self._total_pages))
        self.btn_last.pack(side="left")

        # Bottom selected row detail bar
        detail_card = CardFrame(self, p, padding=(12, 8))
        detail_card.pack(fill="x")
        self._cards.append(detail_card)
        self.detail_var = tk.StringVar(value="点击表格中的任意记录查看账号、作品 ID、三维度与回执详情。")
        ttk.Label(detail_card.inner, textvariable=self.detail_var, style="CardSub.TLabel", wraplength=880).pack(anchor="w")

    def _configure_row_tags(self, p: ThemePalette) -> None:
        tree = self.app.history_tree
        tree.tag_configure("real_ok", foreground=p.text_primary, background=p.bg_card)
        tree.tag_configure("real_fail", foreground=p.danger_fg, background=p.danger_bg)
        tree.tag_configure("real_verify", foreground=p.warning_fg, background=p.warning_bg)
        tree.tag_configure("dry_run", foreground=p.text_muted, background=p.bg_surface)

    def _on_preset_changed(self) -> None:
        preset = self.app.history_date_preset_var.get()
        today = now_cst().date()
        if preset == "今天":
            self.app.history_start_var.set(today.isoformat())
            self.app.history_end_var.set(today.isoformat())
        elif preset == "最近 7 天":
            self.app.history_start_var.set((today - timedelta(days=6)).isoformat())
            self.app.history_end_var.set(today.isoformat())
        elif preset == "最近 30 天":
            self.app.history_start_var.set((today - timedelta(days=29)).isoformat())
            self.app.history_end_var.set(today.isoformat())
        elif preset in {"全部日期", "所选周次"}:
            self.app.history_start_var.set("")
            self.app.history_end_var.set("")
        self._reset_page_and_refresh()

    def _apply_custom_dates(self) -> None:
        self.app.history_date_preset_var.set("自定义")
        self._reset_page_and_refresh()

    def _on_page_size_changed(self) -> None:
        try:
            sz = int(self.app.history_page_size_var.get())
            if sz in {50, 100, 200, 500}:
                self.app.prefs.history_page_size = sz
                self.app._save_prefs()
        except ValueError:
            pass
        self._page_index = 1
        self._render_current_page()

    def _reset_page_and_refresh(self) -> None:
        self._page_index = 1
        self.refresh_from_store()

    def reset_filters(self) -> None:
        self.app.history_date_preset_var.set("所选周次")
        self.app.history_start_var.set("")
        self.app.history_end_var.set("")
        self.app.history_account_var.set("全部账号")
        self.app.history_mode_var.set("全部模式")
        self.app.stats_search_var.set("")
        self._page_index = 1
        self.refresh_from_store()

    def _resolve_filters(self) -> tuple[str | None, str | None, str, str, str, str]:
        preset = self.app.history_date_preset_var.get()
        selected_week = self.app.week_var.get() or None
        week_filter: str | None = selected_week if preset == "所选周次" else None
        start_str = self.app.history_start_var.get().strip()
        end_str = self.app.history_end_var.get().strip()
        if preset == "全部日期":
            start_str = ""
            end_str = ""
        sel_acc_label = self.app.history_account_var.get()
        filter_uid = self.app._stats_account_uid_map.get(sel_acc_label, "") or None
        mode = self.app.history_mode_var.get()
        search_q = self.app.stats_search_var.get().strip()
        return week_filter, filter_uid, start_str, end_str, mode, search_q

    def refresh_from_store(self, *, force: bool = False) -> None:
        if getattr(self.app, "_state_blocked", False):
            return
        week_filter, filter_uid, start_str, end_str, mode, search_q = self._resolve_filters()
        # Trigger incremental JSONL sync before reading mutation_seq
        total_cnt = self.app.store.get_total_count()
        mut_seq = self.app.store.mutation_seq
        sig = (week_filter or "", filter_uid or "", start_str, end_str, mode, search_q, mut_seq, total_cnt)
        if not force and sig == self._last_query_sig:
            return
        self._last_query_sig = sig
        filtered = self.app.store.query_records(
            week_id=week_filter,
            user_id=filter_uid,
            query=search_q,
            include_dry_run=(mode != "仅正式记录"),
            only_dry_run=(mode == "仅演练记录"),
            start_date=start_str or None,
            end_date=end_str or None,
        )
        # Display newest first
        filtered.reverse()
        self._filtered_rows = filtered
        self._render_current_page()

    def _render_current_page(self) -> None:
        tree = self.app.history_tree
        for item in tree.get_children():
            tree.delete(item)
        self._row_map = {}

        total = len(self._filtered_rows)
        dry_cnt = sum(1 for r, _iv in self._filtered_rows if r.dry_run)
        real_cnt = total - dry_cnt
        self._summary_lbl_var.set(f"共 {total} 条（正式 {real_cnt} / 演练 {dry_cnt}）")

        try:
            page_size = max(10, int(self.app.history_page_size_var.get()))
        except ValueError:
            page_size = 100
        self._total_pages = max(1, (total + page_size - 1) // page_size)
        self._page_index = max(1, min(self._page_index, self._total_pages))

        self.page_info_var.set(f"第 {self._page_index} / {self._total_pages} 页")
        self.btn_first.config(state="normal" if self._page_index > 1 else "disabled")
        self.btn_prev.config(state="normal" if self._page_index > 1 else "disabled")
        self.btn_next.config(state="normal" if self._page_index < self._total_pages else "disabled")
        self.btn_last.config(state="normal" if self._page_index < self._total_pages else "disabled")

        if total == 0:
            self._empty_panel.place(relx=0.0, rely=0.14, relwidth=0.96, relheight=0.80)
            self._empty_panel.lift()
            return
        self._empty_panel.place_forget()

        start_idx = (self._page_index - 1) * page_size
        page_rows = self._filtered_rows[start_idx : start_idx + page_size]

        for idx, (rec, interval_label) in enumerate(page_rows):
            iid = f"h_{start_idx + idx}"
            kind_label = "额外" if rec.task_kind == "extra" else "基础"
            if rec.receipt_code == -2:
                result_label = "待核对"
                tag = "real_verify"
            elif rec.dry_run:
                result_label = "成功" if rec.success else "失败"
                tag = "dry_run"
            elif rec.success:
                result_label = "成功"
                tag = "real_ok"
            else:
                result_label = "失败"
                tag = "real_fail"
            mode_label = "演练" if rec.dry_run else "正式"
            tree.insert(
                "",
                "end",
                iid=iid,
                tags=(tag,),
                values=(
                    rec.timestamp_cst,
                    kind_label,
                    rec.song_name,
                    format_score_label(rec, compact=True),
                    interval_label,
                    result_label,
                    rec.receipt_code,
                    mode_label,
                ),
            )
            self._row_map[iid] = (rec, interval_label)

    def go_to_page(self, page: int) -> None:
        target = max(1, min(int(page), self._total_pages))
        if target == self._page_index:
            return
        self._page_index = target
        self._render_current_page()

    def _on_row_selected(self, _event: object | None = None) -> None:
        sel = self.app.history_tree.selection()
        if not sel:
            return
        pair = self._row_map.get(str(sel[0]))
        if not pair:
            return
        rec, iv = pair
        dim_part = (
            " | 三维度: " + " / ".join(f"{k} {v}分" for k, v in rec.dimension_scores.items())
            if rec.dimension_scores
            else ""
        )
        mode_txt = "演练" if rec.dry_run else "正式"
        res_txt = "待核对" if rec.receipt_code == -2 else ("成功" if rec.success else "失败")
        self.detail_var.set(
            f"[{mode_txt}] 《{rec.song_name}》 (workId={rec.work_id or '-'}) | 账号: {rec.nickname or '-'} ({rec.user_id or '-'}) | "
            f"间隔: {iv} | 结果: {res_txt} ({rec.receipt_code}) {rec.receipt_message or ''}{dim_part}"
        )

    def export_csv_action(self) -> None:
        fd = _gui_attr("filedialog", filedialog)
        week_filter, filter_uid, start_str, end_str, mode, search_q = self._resolve_filters()
        default_name = f"ncmp_history_{week_filter or 'filtered'}.csv"
        dest = fd.asksaveasfilename(
            parent=self.app.root,
            title="导出评定历史为 CSV（Excel 兼容）",
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not dest:
            return
        self.app.show_toast("正在后台导出 CSV...", tone="info", duration_ms=1800)
        self.app.controller.export_csv_async(
            dest,
            week_id=week_filter,
            user_id=filter_uid,
            query=search_q,
            include_dry_run=(mode != "仅正式记录"),
            only_dry_run=(mode == "仅演练记录"),
            start_date=start_str or None,
            end_date=end_str or None,
        )

    def apply_theme(self, palette: ThemePalette) -> None:
        for card in self._cards:
            card.apply_theme(palette)
        self._tree_wrap.configure(bg=palette.border)
        self._empty_panel.apply_theme(palette)
        self._configure_row_tags(palette)
