"""Page 8: 系统设置 (Settings) — appearance, window prefs, rating strategy, and dirty tracking."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from ..lifecycle import open_directory
from ..prefs import DEFAULT_HEIGHT, DEFAULT_WIDTH
from ..theme import ThemePalette
from ..widgets import CardFrame, StatusBadge
from ...config import STRATEGY_PRESETS

if TYPE_CHECKING:
    from ..app import NcmpGuiApp


class SettingsPage(ttk.Frame):
    """Scrollable settings page with 4 organized cards and pinned save/dirty status bar."""

    def __init__(self, parent: tk.Misc, app: NcmpGuiApp) -> None:
        super().__init__(parent, style="App.TFrame", padding=(18, 14, 18, 12))
        self.app = app
        p = app.palette
        self._cards: list[CardFrame] = []

        # Scrollable content area
        scroll_container = ttk.Frame(self, style="App.TFrame")
        scroll_container.pack(fill="both", expand=True)

        app.settings_canvas = tk.Canvas(
            scroll_container,
            bg=p.bg_app,
            highlightthickness=0,
            borderwidth=0,
            yscrollincrement=24,
        )
        app.settings_vscroll = ttk.Scrollbar(
            scroll_container,
            orient="vertical",
            command=app.settings_canvas.yview,
        )
        app.settings_canvas.configure(yscrollcommand=app.settings_vscroll.set)
        app.settings_canvas.pack(side="left", fill="both", expand=True)
        app.settings_vscroll.pack(side="right", fill="y", padx=(8, 0))

        app.settings_inner = ttk.Frame(app.settings_canvas, style="App.TFrame", padding=(0, 0, 4, 10))
        app._settings_canvas_window = app.settings_canvas.create_window(
            (0, 0),
            window=app.settings_inner,
            anchor="nw",
        )
        app.settings_inner.bind("<Configure>", app._sync_settings_scrollregion)
        app.settings_canvas.bind("<Configure>", app._sync_settings_canvas_width)

        # Card 1: Appearance & Window Preferences
        ui_card = CardFrame(app.settings_inner, p, padding=(14, 12))
        ui_card.pack(fill="x", pady=(0, 12))
        self._cards.append(ui_card)
        ttk.Label(ui_card.inner, text="外观与窗口偏好（即时生效并保存至本地 ui_prefs.json）", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        ui_row1 = ttk.Frame(ui_card.inner, style="Card.TFrame")
        ui_row1.pack(fill="x", pady=(0, 6))
        ttk.Label(ui_row1, text="界面主题:", style="CardSub.TLabel").pack(side="left", padx=(0, 12))
        app.var_theme_mode = tk.StringVar(value=app.prefs.theme)
        ttk.Radiobutton(
            ui_row1,
            text="浅色模式（低饱和灰白 + 音乐红）",
            value="light",
            variable=app.var_theme_mode,
            style="Card.TRadiobutton",
            command=lambda: app.set_theme_mode("light"),
        ).pack(side="left", padx=(0, 18))
        ttk.Radiobutton(
            ui_row1,
            text="深色模式（护眼深灰 + 音乐红）",
            value="dark",
            variable=app.var_theme_mode,
            style="Card.TRadiobutton",
            command=lambda: app.set_theme_mode("dark"),
        ).pack(side="left")

        ui_row2 = ttk.Frame(ui_card.inner, style="Card.TFrame")
        ui_row2.pack(fill="x")
        app.var_remember_geometry = tk.BooleanVar(value=app.prefs.remember_geometry)
        ttk.Checkbutton(
            ui_row2,
            text="记住窗口位置和大小（多屏断开时自动裁剪回可视区域）",
            variable=app.var_remember_geometry,
            style="Card.TCheckbutton",
            command=app._on_remember_geometry_toggled,
        ).pack(side="left")
        ttk.Button(
            ui_row2,
            text=f"重置默认尺寸 ({DEFAULT_WIDTH}×{DEFAULT_HEIGHT})",
            style="Compact.TButton",
            command=app.reset_window_geometry,
        ).pack(side="right")

        # Card 2: Base Rating Strategy
        base_card = CardFrame(app.settings_inner, p, padding=(14, 12))
        base_card.pack(fill="x", pady=(0, 12))
        self._cards.append(base_card)
        ttk.Label(base_card.inner, text="评定基础策略", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 6))

        preset_row = ttk.Frame(base_card.inner, style="Card.TFrame")
        preset_row.pack(fill="x", pady=(0, 8))
        ttk.Label(preset_row, text="场景预设:", style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        for preset in STRATEGY_PRESETS:
            ttk.Button(
                preset_row,
                text=preset.label,
                style="Compact.TButton",
                command=lambda k=preset.key: app.apply_strategy_preset_to_form(k),
            ).pack(side="left", padx=(0, 6))
        ttk.Label(preset_row, text="（仅填充表单，需点击“保存配置”生效）", style="CardMuted.TLabel").pack(side="left", padx=(4, 0))

        g2 = ttk.Frame(base_card.inner, style="Card.TFrame")
        g2.pack(fill="x")
        g2.columnconfigure(1, weight=1)
        g2.columnconfigure(3, weight=1)

        app.var_enable_extra = tk.BooleanVar(value=True)
        app.var_sync_circle = tk.BooleanVar(value=False)
        app.var_base_limit = tk.IntVar(value=5)
        app.var_extra_limit = tk.IntVar(value=15)
        app.var_score_min = tk.IntVar(value=3)
        app.var_score_max = tk.IntVar(value=5)
        app.var_score_weights = tk.StringVar(value="0.25, 0.5, 0.25")
        app.var_comment = tk.StringVar(value="")

        ttk.Checkbutton(g2, text="自动完成额外评定任务 (enable_extra)", variable=app.var_enable_extra, style="Card.TCheckbutton").grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(g2, text="同步到云圈 (sync_yun_circle)", variable=app.var_sync_circle, style="Card.TCheckbutton").grid(row=0, column=2, columnspan=2, sticky="w", pady=4)

        ttk.Label(g2, text="基础任务每日上限:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Spinbox(g2, from_=0, to=50, textvariable=app.var_base_limit, width=10).grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(g2, text="额外评定每日上限:", style="CardSub.TLabel").grid(row=1, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Spinbox(g2, from_=0, to=100, textvariable=app.var_extra_limit, width=10).grid(row=1, column=3, sticky="w", pady=4)

        ttk.Label(g2, text="最低评分 (1~5):", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Spinbox(g2, from_=1, to=5, textvariable=app.var_score_min, width=10).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(g2, text="最高评分 (1~5):", style="CardSub.TLabel").grid(row=2, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Spinbox(g2, from_=1, to=5, textvariable=app.var_score_max, width=10).grid(row=2, column=3, sticky="w", pady=4)

        ttk.Label(g2, text="评分权重 (逗号分隔):", style="CardSub.TLabel").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g2, textvariable=app.var_score_weights).grid(row=3, column=1, columnspan=3, sticky="ew", pady=4)

        ttk.Label(g2, text="评定评论 (留空不评论):", style="CardSub.TLabel").grid(row=4, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g2, textvariable=app.var_comment).grid(row=4, column=1, columnspan=3, sticky="ew", pady=4)

        # Card 3: Human-like Timing & Risk Protection
        risk_card = CardFrame(app.settings_inner, p, padding=(14, 12))
        risk_card.pack(fill="x", pady=(0, 12))
        self._cards.append(risk_card)
        ttk.Label(risk_card.inner, text="拟人节奏与风控保护", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        g3 = ttk.Frame(risk_card.inner, style="Card.TFrame")
        g3.pack(fill="x")
        g3.columnconfigure(1, weight=1)
        g3.columnconfigure(3, weight=1)

        app.var_delay_min = tk.StringVar(value="20")
        app.var_delay_max = tk.StringVar(value="38")
        app.var_first_delay = tk.BooleanVar(value=True)
        app.var_shuffle_works = tk.BooleanVar(value=True)
        app.var_long_pause_prob = tk.StringVar(value="0.2")
        app.var_max_streak = tk.IntVar(value=3)
        app.var_cooldown_hours = tk.StringVar(value="12")

        ttk.Label(g3, text="最小延时 (秒):", style="CardSub.TLabel").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g3, textvariable=app.var_delay_min, width=12).grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(g3, text="最大延时 (秒):", style="CardSub.TLabel").grid(row=0, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Entry(g3, textvariable=app.var_delay_max, width=12).grid(row=0, column=3, sticky="w", pady=4)

        ttk.Checkbutton(g3, text="首首歌前也模拟听歌等待 (first_delay_enabled)", variable=app.var_first_delay, style="Card.TCheckbutton").grid(row=1, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(g3, text="随机打乱待评歌曲顺序 (shuffle_works)", variable=app.var_shuffle_works, style="Card.TCheckbutton").grid(row=1, column=2, columnspan=2, sticky="w", pady=4)

        ttk.Label(g3, text="随机长停顿概率 (0~1):", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g3, textvariable=app.var_long_pause_prob, width=12).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(g3, text="防连号同分上限 (0=关闭):", style="CardSub.TLabel").grid(row=2, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Spinbox(g3, from_=0, to=10, textvariable=app.var_max_streak, width=10).grid(row=2, column=3, sticky="w", pady=4)

        ttk.Label(g3, text="风控冷却保护 (小时):", style="CardSub.TLabel").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g3, textvariable=app.var_cooldown_hours, width=12).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Label(g3, text="（触发 8821 / -462 / 460 / 405 后本地冷却时长）", style="CardMuted.TLabel").grid(row=3, column=2, columnspan=2, sticky="w", pady=4, padx=(12, 0))

        # Card 4: Random Skip & Three-Dimensional Evaluation
        adv_card = CardFrame(app.settings_inner, p, padding=(14, 12))
        adv_card.pack(fill="x", pady=(0, 4))
        self._cards.append(adv_card)
        ttk.Label(adv_card.inner, text="随机休息与三维度拟人评定", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 8))

        g4 = ttk.Frame(adv_card.inner, style="Card.TFrame")
        g4.pack(fill="x")
        g4.columnconfigure(1, weight=1)
        g4.columnconfigure(3, weight=1)

        app.var_random_skip_enabled = tk.BooleanVar(value=False)
        app.var_random_skip_prob = tk.StringVar(value="0.15")
        app.var_max_skip_week = tk.IntVar(value=2)
        app.var_target_period_score = tk.StringVar(value="340")
        app.var_enable_multi_dim = tk.BooleanVar(value=True)
        app.var_multi_dim_prob = tk.StringVar(value="0")
        app.var_multi_dim_names = tk.StringVar(value="词曲, 编曲, 演唱")

        ttk.Checkbutton(
            g4,
            text="启用随机某天不打分 (random_skip_enabled · 拟人休息)",
            variable=app.var_random_skip_enabled,
            style="Card.TCheckbutton",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(g4, text="每日跳过概率 (0~1):", style="CardSub.TLabel").grid(row=0, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Entry(g4, textvariable=app.var_random_skip_prob, width=10).grid(row=0, column=3, sticky="w", pady=4)

        ttk.Label(g4, text="每周最多随机休息 (天):", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Spinbox(g4, from_=0, to=7, textvariable=app.var_max_skip_week, width=10).grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(g4, text="本期目标分数:", style="CardSub.TLabel").grid(row=1, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Entry(g4, textvariable=app.var_target_period_score, width=10).grid(row=1, column=3, sticky="w", pady=4)

        ttk.Label(
            g4,
            text="（目标分数用于评定日历“按目标分数规划”、达标状态提示与随机休息护栏基准；建议 ≥340 分以稳妥高于 320 分保级线）",
            style="CardMuted.TLabel",
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 4))

        ttk.Separator(g4, orient="horizontal").grid(row=3, column=0, columnspan=4, sticky="ew", pady=(10, 8))

        ttk.Checkbutton(
            g4,
            text="启用三维度歌曲拟人评定 (enable_multi_dimension)",
            variable=app.var_enable_multi_dim,
            style="Card.TCheckbutton",
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(g4, text="三维度比例 (0~1):", style="CardSub.TLabel").grid(row=4, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Entry(g4, textvariable=app.var_multi_dim_prob, width=10).grid(row=4, column=3, sticky="w", pady=4)

        ttk.Label(g4, text="三维度名称 (逗号分隔):", style="CardSub.TLabel").grid(row=5, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g4, textvariable=app.var_multi_dim_names).grid(row=5, column=1, columnspan=3, sticky="ew", pady=4)

        # Card 5: Notification Center (Webhook + Windows Desktop Toast)
        notify_card = CardFrame(app.settings_inner, p, padding=(14, 12))
        notify_card.pack(fill="x", pady=(12, 4))
        self._cards.append(notify_card)
        ttk.Label(notify_card.inner, text="通知推送中心（Cookie 失效 / 风控 / 待核对实时提醒，正文自动脱敏）", style="CardTitle.TLabel").pack(
            anchor="w", pady=(0, 8)
        )

        g5 = ttk.Frame(notify_card.inner, style="Card.TFrame")
        g5.pack(fill="x")
        g5.columnconfigure(1, weight=1)
        g5.columnconfigure(3, weight=1)

        app.var_notify_enabled = tk.BooleanVar(value=False)
        app.var_notify_channel = tk.StringVar(value="generic")
        app.var_notify_webhook = tk.StringVar(value="")
        app.var_notify_secret = tk.StringVar(value="")
        app.var_notify_auth = tk.BooleanVar(value=True)
        app.var_notify_risk = tk.BooleanVar(value=True)
        app.var_notify_verify = tk.BooleanVar(value=True)
        app.var_notify_fail = tk.BooleanVar(value=True)
        app.var_notify_success = tk.BooleanVar(value=False)
        app.var_notify_cooldown = tk.StringVar(value="30")

        ttk.Checkbutton(
            g5,
            text="启用通知推送 (notify.enabled)",
            variable=app.var_notify_enabled,
            style="Card.TCheckbutton",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(g5, text="推送渠道:", style="CardSub.TLabel").grid(row=0, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Combobox(
            g5,
            textvariable=app.var_notify_channel,
            values=("generic", "feishu", "dingtalk", "wecom", "pushplus", "serverchan", "windows"),
            state="readonly",
            width=14,
        ).grid(row=0, column=3, sticky="w", pady=4)

        ttk.Label(g5, text="Webhook URL:", style="CardSub.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g5, textvariable=app.var_notify_webhook).grid(row=1, column=1, columnspan=3, sticky="ew", pady=4)

        ttk.Label(g5, text="Secret / Token:", style="CardSub.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
        ttk.Entry(g5, textvariable=app.var_notify_secret, show="*").grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Label(g5, text="告警冷却 (分钟):", style="CardSub.TLabel").grid(row=2, column=2, sticky="w", pady=4, padx=(12, 8))
        ttk.Entry(g5, textvariable=app.var_notify_cooldown, width=10).grid(row=2, column=3, sticky="w", pady=4)

        evt_row = ttk.Frame(notify_card.inner, style="Card.TFrame")
        evt_row.pack(fill="x", pady=(6, 0))
        for label, var in (
            ("登录失效", app.var_notify_auth),
            ("风控拦截", app.var_notify_risk),
            ("结果待核对", app.var_notify_verify),
            ("部分/失败", app.var_notify_fail),
            ("完成摘要", app.var_notify_success),
        ):
            ttk.Checkbutton(evt_row, text=label, variable=var, style="Card.TCheckbutton").pack(side="left", padx=(0, 12))
        ttk.Button(
            evt_row,
            text="发送测试通知",
            style="Compact.TButton",
            command=app.controller.send_test_notification_async,
        ).pack(side="right")

        # Pinned bottom save bar
        save_bar = ttk.Frame(self, style="App.TFrame")
        save_bar.pack(fill="x", pady=(10, 0))

        app.cfg_path_var = tk.StringVar(value=f"配置文件: {app.cfg.config_path}")
        ttk.Label(save_bar, textvariable=app.cfg_path_var, style="AppSub.TLabel").pack(side="left")

        app.settings_dirty_badge = StatusBadge(save_bar, p, text="未保存修改", tone="warning", padx=8, pady=2)
        # Hidden until dirty

        ttk.Button(save_bar, text="打开配置目录", style="Compact.TButton", command=lambda: open_directory(app.cfg.config_path.parent)).pack(side="right", padx=(6, 0))
        ttk.Button(save_bar, text="重新加载", style="Compact.TButton", command=app._reload_config_action).pack(side="right", padx=(6, 0))
        ttk.Button(save_bar, text="保存配置", style="Accent.TButton", command=app._save_settings_action).pack(side="right")

    def set_dirty_indicator(self, dirty: bool) -> None:
        if dirty:
            self.app.settings_dirty_badge.pack(side="left", padx=(10, 0))
        else:
            self.app.settings_dirty_badge.pack_forget()

    def apply_theme(self, palette: ThemePalette) -> None:
        self.app.settings_canvas.configure(bg=palette.bg_app)
        for card in self._cards:
            card.apply_theme(palette)
        self.app.settings_dirty_badge.apply_theme(palette)
