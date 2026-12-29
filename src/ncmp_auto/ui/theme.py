"""Light/dark theme palettes, Windows DPI awareness, DWM titlebar sync, and ttk styling."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable

FONT_FAMILY = "Microsoft YaHei UI"
MONO_FAMILY = "Consolas"


@dataclass(frozen=True)
class ThemePalette:
    name: str  # "light" | "dark"
    is_dark: bool

    # Surfaces
    bg_app: str
    bg_sidebar: str
    bg_topbar: str
    bg_card: str
    bg_surface: str
    bg_input: str
    bg_hover: str
    bg_selected: str
    border: str
    border_strong: str

    # Brand music-red accent
    accent: str
    accent_hover: str
    accent_pressed: str
    accent_soft: str
    accent_text: str

    # Text
    text_primary: str
    text_secondary: str
    text_muted: str

    # Semantic states
    success_fg: str
    success_bg: str
    warning_fg: str
    warning_bg: str
    danger_fg: str
    danger_bg: str
    info_fg: str
    info_bg: str
    neutral_fg: str
    neutral_bg: str

    # Log level colors
    log_info: str
    log_warning: str
    log_error: str
    log_debug: str

    # Charts
    chart_base: str
    chart_extra: str
    chart_dry: str
    chart_weekly: str
    chart_period: str
    chart_grid: str

    # Scrollbar / Tooltip / Toast
    scroll_track: str
    scroll_thumb: str
    tooltip_bg: str
    tooltip_fg: str
    tooltip_border: str


LIGHT_PALETTE = ThemePalette(
    name="light",
    is_dark=False,
    bg_app="#F5F6F8",
    bg_sidebar="#FFFFFF",
    bg_topbar="#FFFFFF",
    bg_card="#FFFFFF",
    bg_surface="#F8F9FB",
    bg_input="#FFFFFF",
    bg_hover="#F0F2F5",
    bg_selected="#FDF1F0",
    border="#E5E8EE",
    border_strong="#D0D6DF",
    accent="#D33A31",
    accent_hover="#B82E26",
    accent_pressed="#9A241E",
    accent_soft="#FDF1F0",
    accent_text="#FFFFFF",
    text_primary="#1C1F26",
    text_secondary="#5E6675",
    text_muted="#8C95A6",
    success_fg="#16794B",
    success_bg="#EAF7F0",
    warning_fg="#A66300",
    warning_bg="#FFF6E6",
    danger_fg="#C62828",
    danger_bg="#FDECEC",
    info_fg="#1D5BD6",
    info_bg="#EDF4FF",
    neutral_fg="#5E6675",
    neutral_bg="#F1F3F6",
    log_info="#1C1F26",
    log_warning="#A66300",
    log_error="#C62828",
    log_debug="#6C7584",
    chart_base="#D33A31",
    chart_extra="#E88B4D",
    chart_dry="#B0B8C5",
    chart_weekly="#D33A31",
    chart_period="#1D5BD6",
    chart_grid="#E9ECF1",
    scroll_track="#F1F3F6",
    scroll_thumb="#C8CFD9",
    tooltip_bg="#1F242D",
    tooltip_fg="#F5F7FA",
    tooltip_border="#363E4D",
)

DARK_PALETTE = ThemePalette(
    name="dark",
    is_dark=True,
    bg_app="#14161A",
    bg_sidebar="#1B1E24",
    bg_topbar="#1B1E24",
    bg_card="#1F232B",
    bg_surface="#262B35",
    bg_input="#181B21",
    bg_hover="#2A303C",
    bg_selected="#341F21",
    border="#2E3440",
    border_strong="#3E4656",
    accent="#E04F47",
    accent_hover="#EB625A",
    accent_pressed="#C73E37",
    accent_soft="#341F21",
    accent_text="#FFFFFF",
    text_primary="#ECEFF4",
    text_secondary="#A6B0C0",
    text_muted="#727D90",
    success_fg="#52D18E",
    success_bg="#183024",
    warning_fg="#F5B841",
    warning_bg="#332814",
    danger_fg="#F47272",
    danger_bg="#361C1E",
    info_fg="#6BA3FF",
    info_bg="#182840",
    neutral_fg="#A6B0C0",
    neutral_bg="#252A34",
    log_info="#ECEFF4",
    log_warning="#F5B841",
    log_error="#F47272",
    log_debug="#8C97AA",
    chart_base="#E04F47",
    chart_extra="#F09E65",
    chart_dry="#5B6577",
    chart_weekly="#E04F47",
    chart_period="#6BA3FF",
    chart_grid="#2A303B",
    scroll_track="#181B21",
    scroll_thumb="#3E4656",
    tooltip_bg="#2B313E",
    tooltip_fg="#F0F3F8",
    tooltip_border="#485266",
)


def get_palette(mode: str) -> ThemePalette:
    return DARK_PALETTE if str(mode).lower() == "dark" else LIGHT_PALETTE


def enable_windows_dpi_awareness() -> None:
    """Enable the best available Windows DPI awareness mode before creating Tk root."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    for level in (2, 1):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(level)
            return
        except Exception:
            continue
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_windows_titlebar_theme(window: tk.Misc, is_dark: bool) -> None:
    """Synchronize native Windows 10/11 window titlebar dark mode via DWM."""
    if sys.platform != "win32":
        return
    try:
        top = window.winfo_toplevel()
        hwnd = ctypes.windll.user32.GetParent(top.winfo_id()) or top.winfo_id()
        value = ctypes.c_int(1 if is_dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (20 on Win11/20H1+, 19 on older Win10)
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                attr,
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                break
    except Exception:
        pass


def detect_tk_scale(root: tk.Tk) -> float:
    """Return relative UI scale factor (>= 1.0) derived from Tk's DPI scaling."""
    try:
        scaling = float(root.tk.call("tk", "scaling"))
        return max(1.0, min(2.0, scaling / (96.0 / 72.0)))
    except Exception:
        return 1.0


def apply_ttk_theme(style: ttk.Style, palette: ThemePalette, scale: float = 1.0) -> None:
    """Configure a unified `clam`-based ttk theme that cleanly skins light & dark modes."""
    available = set(style.theme_names())
    if "clam" in available:
        style.theme_use("clam")

    pad_x = max(10, int(round(12 * scale)))
    pad_y = max(5, int(round(6 * scale)))
    row_h = max(26, int(round(28 * scale)))

    # Global base defaults
    style.configure(
        ".",
        font=(FONT_FAMILY, 9),
        background=palette.bg_app,
        foreground=palette.text_primary,
        bordercolor=palette.border,
        lightcolor=palette.border,
        darkcolor=palette.border,
        focuscolor=palette.accent,
        troughcolor=palette.scroll_track,
    )

    # Frames
    style.configure("App.TFrame", background=palette.bg_app)
    style.configure("Sidebar.TFrame", background=palette.bg_sidebar)
    style.configure("Topbar.TFrame", background=palette.bg_topbar)
    style.configure("Card.TFrame", background=palette.bg_card)
    style.configure("Surface.TFrame", background=palette.bg_surface)

    # LabelFrames (subtle flat border)
    style.configure(
        "Card.TLabelframe",
        background=palette.bg_card,
        bordercolor=palette.border,
        borderwidth=1,
        relief="solid",
    )
    style.configure(
        "Card.TLabelframe.Label",
        background=palette.bg_card,
        foreground=palette.text_primary,
        font=(FONT_FAMILY, 10, "bold"),
    )

    # Typography labels
    style.configure("Brand.TLabel", background=palette.bg_topbar, foreground=palette.accent, font=(FONT_FAMILY, 13, "bold"))
    style.configure("PageTitle.TLabel", background=palette.bg_topbar, foreground=palette.text_primary, font=(FONT_FAMILY, 12, "bold"))
    style.configure("TopSub.TLabel", background=palette.bg_topbar, foreground=palette.text_secondary, font=(FONT_FAMILY, 9))
    style.configure("AppTitle.TLabel", background=palette.bg_app, foreground=palette.text_primary, font=(FONT_FAMILY, 11, "bold"))
    style.configure("AppSub.TLabel", background=palette.bg_app, foreground=palette.text_secondary, font=(FONT_FAMILY, 9))
    style.configure("CardTitle.TLabel", background=palette.bg_card, foreground=palette.text_primary, font=(FONT_FAMILY, 10, "bold"))
    style.configure("CardBody.TLabel", background=palette.bg_card, foreground=palette.text_primary, font=(FONT_FAMILY, 9))
    style.configure("CardSub.TLabel", background=palette.bg_card, foreground=palette.text_secondary, font=(FONT_FAMILY, 9))
    style.configure("CardMuted.TLabel", background=palette.bg_card, foreground=palette.text_muted, font=(FONT_FAMILY, 8))
    style.configure("Surface.TLabel", background=palette.bg_surface, foreground=palette.text_secondary, font=(FONT_FAMILY, 9))
    style.configure("SidebarMuted.TLabel", background=palette.bg_sidebar, foreground=palette.text_muted, font=(FONT_FAMILY, 8))
    style.configure("MetricLabel.TLabel", background=palette.bg_card, foreground=palette.text_secondary, font=(FONT_FAMILY, 9))
    style.configure("MetricValue.TLabel", background=palette.bg_card, foreground=palette.text_primary, font=(FONT_FAMILY, 15, "bold"))
    style.configure("MetricAccent.TLabel", background=palette.bg_card, foreground=palette.accent, font=(FONT_FAMILY, 15, "bold"))
    style.configure("MetricSub.TLabel", background=palette.bg_card, foreground=palette.text_muted, font=(FONT_FAMILY, 8))

    # Buttons — Secondary (default)
    style.configure(
        "TButton",
        font=(FONT_FAMILY, 9),
        padding=(pad_x, pad_y),
        background=palette.bg_card,
        foreground=palette.text_primary,
        bordercolor=palette.border_strong,
        lightcolor=palette.border_strong,
        darkcolor=palette.border_strong,
        borderwidth=1,
        relief="solid",
    )
    style.map(
        "TButton",
        background=[
            ("disabled", palette.bg_surface),
            ("pressed", palette.bg_selected),
            ("active", palette.bg_hover),
        ],
        foreground=[
            ("disabled", palette.text_muted),
            ("active", palette.text_primary),
        ],
        bordercolor=[
            ("disabled", palette.border),
            ("active", palette.border_strong),
        ],
    )

    # Buttons — Compact (toolbars & table actions)
    style.configure(
        "Compact.TButton",
        font=(FONT_FAMILY, 9),
        padding=(max(8, int(round(9 * scale))), max(4, int(round(4 * scale)))),
        background=palette.bg_card,
        foreground=palette.text_primary,
        bordercolor=palette.border_strong,
        borderwidth=1,
        relief="solid",
    )
    style.map(
        "Compact.TButton",
        background=[
            ("disabled", palette.bg_surface),
            ("pressed", palette.bg_selected),
            ("active", palette.bg_hover),
        ],
        foreground=[("disabled", palette.text_muted)],
    )

    # Buttons — Primary Music Red Accent
    style.configure(
        "Accent.TButton",
        font=(FONT_FAMILY, 9, "bold"),
        padding=(pad_x + 2, pad_y),
        background=palette.accent,
        foreground=palette.accent_text,
        bordercolor=palette.accent,
        lightcolor=palette.accent,
        darkcolor=palette.accent,
        borderwidth=1,
        relief="solid",
    )
    style.map(
        "Accent.TButton",
        background=[
            ("disabled", palette.border_strong),
            ("pressed", palette.accent_pressed),
            ("active", palette.accent_hover),
        ],
        foreground=[
            ("disabled", palette.text_muted),
            ("active", palette.accent_text),
        ],
        bordercolor=[
            ("disabled", palette.border_strong),
            ("pressed", palette.accent_pressed),
            ("active", palette.accent_hover),
        ],
    )

    # Buttons — Danger outline
    style.configure(
        "Danger.TButton",
        font=(FONT_FAMILY, 9),
        padding=(pad_x, pad_y),
        background=palette.danger_bg,
        foreground=palette.danger_fg,
        bordercolor=palette.danger_fg,
        borderwidth=1,
        relief="solid",
    )
    style.map(
        "Danger.TButton",
        background=[("disabled", palette.bg_surface), ("active", palette.danger_fg)],
        foreground=[("disabled", palette.text_muted), ("active", "#FFFFFF")],
    )

    # Buttons — Subtle Ghost
    style.configure(
        "Ghost.TButton",
        font=(FONT_FAMILY, 9),
        padding=(max(8, int(round(9 * scale))), max(4, int(round(5 * scale)))),
        background=palette.bg_topbar,
        foreground=palette.text_secondary,
        bordercolor=palette.border,
        borderwidth=1,
        relief="solid",
    )
    style.map(
        "Ghost.TButton",
        background=[("active", palette.bg_hover), ("pressed", palette.bg_selected)],
        foreground=[("active", palette.text_primary)],
    )

    # Entry & Spinbox
    style.configure(
        "TEntry",
        padding=(7, 5),
        fieldbackground=palette.bg_input,
        foreground=palette.text_primary,
        insertcolor=palette.text_primary,
        bordercolor=palette.border_strong,
        lightcolor=palette.border_strong,
        darkcolor=palette.border_strong,
        borderwidth=1,
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", palette.accent), ("disabled", palette.border)],
        fieldbackground=[("disabled", palette.bg_surface), ("readonly", palette.bg_surface)],
        foreground=[("disabled", palette.text_muted)],
    )
    style.configure(
        "TSpinbox",
        padding=(6, 4),
        fieldbackground=palette.bg_input,
        foreground=palette.text_primary,
        background=palette.bg_surface,
        arrowcolor=palette.text_secondary,
        bordercolor=palette.border_strong,
        borderwidth=1,
    )
    style.map(
        "TSpinbox",
        bordercolor=[("focus", palette.accent)],
        fieldbackground=[("disabled", palette.bg_surface)],
        foreground=[("disabled", palette.text_muted)],
    )

    # Combobox
    style.configure(
        "TCombobox",
        padding=(7, 5),
        fieldbackground=palette.bg_input,
        background=palette.bg_surface,
        foreground=palette.text_primary,
        arrowcolor=palette.text_secondary,
        bordercolor=palette.border_strong,
        lightcolor=palette.border_strong,
        darkcolor=palette.border_strong,
        selectbackground=palette.accent_soft,
        selectforeground=palette.text_primary,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", palette.bg_input), ("disabled", palette.bg_surface)],
        background=[("active", palette.bg_hover), ("disabled", palette.bg_surface)],
        foreground=[("disabled", palette.text_muted), ("readonly", palette.text_primary)],
        bordercolor=[("focus", palette.accent), ("active", palette.border_strong)],
    )

    # Checkbutton & Radiobutton
    for prefix, bg in (("Card", palette.bg_card), ("App", palette.bg_app), ("Surface", palette.bg_surface)):
        style.configure(
            f"{prefix}.TCheckbutton",
            background=bg,
            foreground=palette.text_primary,
            indicatorbackground=palette.bg_input,
            indicatorforeground=palette.accent,
        )
        style.map(
            f"{prefix}.TCheckbutton",
            background=[("active", bg)],
            foreground=[("disabled", palette.text_muted)],
            indicatorbackground=[("selected", palette.accent), ("active", palette.bg_hover)],
            indicatorforeground=[("selected", "#FFFFFF")],
        )
        style.configure(
            f"{prefix}.TRadiobutton",
            background=bg,
            foreground=palette.text_primary,
            indicatorbackground=palette.bg_input,
            indicatorforeground=palette.accent,
        )
        style.map(
            f"{prefix}.TRadiobutton",
            background=[("active", bg)],
            indicatorbackground=[("selected", palette.accent)],
            indicatorforeground=[("selected", "#FFFFFF")],
        )

    style.configure("TCheckbutton", background=palette.bg_card, foreground=palette.text_primary)
    style.configure("TRadiobutton", background=palette.bg_card, foreground=palette.text_primary)

    # Treeview
    style.configure(
        "Treeview",
        rowheight=row_h,
        font=(FONT_FAMILY, 9),
        background=palette.bg_card,
        fieldbackground=palette.bg_card,
        foreground=palette.text_primary,
        bordercolor=palette.border,
        borderwidth=0,
    )
    style.map(
        "Treeview",
        background=[("selected", palette.accent_soft)],
        foreground=[("selected", palette.text_primary)],
    )
    style.configure(
        "Treeview.Heading",
        font=(FONT_FAMILY, 9, "bold"),
        background=palette.bg_surface,
        foreground=palette.text_secondary,
        bordercolor=palette.border,
        relief="flat",
        padding=(8, 6),
    )
    style.map(
        "Treeview.Heading",
        background=[("active", palette.bg_hover)],
        foreground=[("active", palette.text_primary)],
    )

    # Progressbar
    style.configure(
        "Accent.Horizontal.TProgressbar",
        background=palette.accent,
        troughcolor=palette.bg_surface,
        bordercolor=palette.border,
        lightcolor=palette.accent,
        darkcolor=palette.accent,
        thickness=10,
    )

    # Scrollbar
    style.configure(
        "Vertical.TScrollbar",
        background=palette.scroll_thumb,
        troughcolor=palette.scroll_track,
        bordercolor=palette.scroll_track,
        arrowcolor=palette.text_secondary,
        gripcount=0,
        width=11,
    )
    style.map(
        "Vertical.TScrollbar",
        background=[("active", palette.text_muted), ("pressed", palette.accent)],
    )
    style.configure(
        "Horizontal.TScrollbar",
        background=palette.scroll_thumb,
        troughcolor=palette.scroll_track,
        bordercolor=palette.scroll_track,
        arrowcolor=palette.text_secondary,
        gripcount=0,
        width=11,
    )

    # Separator
    style.configure("TSeparator", background=palette.border)

    # Option DB for Combobox dropdown popups in dark/light mode
    master = style.master
    if isinstance(master, tk.Misc):
        master.option_add("*TCombobox*Listbox.background", palette.bg_card)
        master.option_add("*TCombobox*Listbox.foreground", palette.text_primary)
        master.option_add("*TCombobox*Listbox.selectBackground", palette.accent_soft)
        master.option_add("*TCombobox*Listbox.selectForeground", palette.text_primary)
        master.option_add("*TCombobox*Listbox.font", (FONT_FAMILY, 9))


class ThemeManager:
    """Manages active ThemePalette and broadcasts theme switches to subscribed widgets."""

    def __init__(self, root: tk.Tk, initial_mode: str = "light") -> None:
        self.root = root
        self.scale = detect_tk_scale(root)
        self.style = ttk.Style(root)
        self._palette: ThemePalette = get_palette(initial_mode)
        self._listeners: list[Callable[[ThemePalette], None]] = []
        self._apply_root()

    @property
    def palette(self) -> ThemePalette:
        return self._palette

    @property
    def mode(self) -> str:
        return self._palette.name

    def subscribe(self, callback: Callable[[ThemePalette], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[ThemePalette], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _apply_root(self) -> None:
        apply_ttk_theme(self.style, self._palette, scale=self.scale)
        try:
            self.root.configure(bg=self._palette.bg_app)
        except tk.TclError:
            pass
        apply_windows_titlebar_theme(self.root, self._palette.is_dark)

    def set_mode(self, mode: str) -> ThemePalette:
        target = get_palette(mode)
        if target.name == self._palette.name:
            return self._palette
        self._palette = target
        self._apply_root()
        for cb in list(self._listeners):
            try:
                cb(self._palette)
            except (tk.TclError, RuntimeError):
                pass
        return self._palette

    def toggle(self) -> ThemePalette:
        return self.set_mode("light" if self._palette.is_dark else "dark")
