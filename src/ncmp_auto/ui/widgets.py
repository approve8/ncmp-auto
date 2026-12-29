"""Reusable modern Tkinter + ttk UI components with full light/dark theme support."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import ttk
from typing import Callable, Sequence

from .lifecycle import TimerRegistry
from .theme import FONT_FAMILY, ThemePalette

BADGE_TONES = ("neutral", "success", "warning", "danger", "info", "accent")


def _tone_colors(palette: ThemePalette, tone: str) -> tuple[str, str]:
    if tone == "success":
        return palette.success_fg, palette.success_bg
    if tone == "warning":
        return palette.warning_fg, palette.warning_bg
    if tone == "danger":
        return palette.danger_fg, palette.danger_bg
    if tone == "info":
        return palette.info_fg, palette.info_bg
    if tone == "accent":
        return palette.accent, palette.accent_soft
    return palette.neutral_fg, palette.neutral_bg


class CardFrame(tk.Frame):
    """Flat modern card container with a crisp 1px border."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        *,
        padding: tuple[int, int] | int = (14, 12),
    ) -> None:
        super().__init__(parent, bg=palette.border, bd=0, highlightthickness=0)
        self.body = tk.Frame(self, bg=palette.bg_card, bd=0, highlightthickness=0)
        if isinstance(padding, tuple):
            px, py = padding
        else:
            px = py = int(padding)
        self.body.pack(fill="both", expand=True, padx=1, pady=1)
        self.inner = ttk.Frame(self.body, style="Card.TFrame", padding=(px, py))
        self.inner.pack(fill="both", expand=True)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(bg=palette.border)
        self.body.configure(bg=palette.bg_card)


class MetricCard(CardFrame):
    """Dashboard/KPI summary card showing title, primary value, and optional caption."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        label: str,
        value_var: tk.StringVar,
        *,
        sub_var: tk.StringVar | None = None,
        accent: bool = False,
        padding: tuple[int, int] = (14, 12),
    ) -> None:
        super().__init__(parent, palette, padding=padding)
        self._accent = accent
        self.accent_bar = tk.Frame(self.body, bg=palette.accent if accent else palette.bg_card, height=2)
        self.accent_bar.place(relx=0.0, rely=0.0, relwidth=1.0, height=2)

        self.label_widget = ttk.Label(self.inner, text=label, style="MetricLabel.TLabel")
        self.label_widget.pack(anchor="w")

        self.value_widget = ttk.Label(
            self.inner,
            textvariable=value_var,
            style="MetricAccent.TLabel" if accent else "MetricValue.TLabel",
        )
        self.value_widget.pack(anchor="w", pady=(5, 0))

        self.sub_widget: ttk.Label | None = None
        if sub_var is not None:
            self.sub_widget = ttk.Label(self.inner, textvariable=sub_var, style="MetricSub.TLabel")
            self.sub_widget.pack(anchor="w", pady=(3, 0))

    def apply_theme(self, palette: ThemePalette) -> None:
        super().apply_theme(palette)
        self.accent_bar.configure(bg=palette.accent if self._accent else palette.bg_card)


class StatusBadge(tk.Label):
    """Compact semantic pill badge for task, account, and plan statuses."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        *,
        text: str = "",
        textvariable: tk.StringVar | None = None,
        tone: str = "neutral",
        padx: int = 8,
        pady: int = 2,
        font_size: int = 8,
    ) -> None:
        self._tone = tone if tone in BADGE_TONES else "neutral"
        fg, bg = _tone_colors(palette, self._tone)
        kwargs: dict[str, object] = {
            "fg": fg,
            "bg": bg,
            "padx": padx,
            "pady": pady,
            "font": (FONT_FAMILY, font_size, "bold"),
            "bd": 0,
            "highlightthickness": 0,
        }
        if textvariable is not None:
            kwargs["textvariable"] = textvariable
        else:
            kwargs["text"] = text
        super().__init__(parent, **kwargs)  # type: ignore[arg-type]

    def set_tone(self, tone: str, palette: ThemePalette, text: str | None = None) -> None:
        self._tone = tone if tone in BADGE_TONES else "neutral"
        fg, bg = _tone_colors(palette, self._tone)
        self.configure(fg=fg, bg=bg)
        if text is not None:
            self.configure(text=text)

    def apply_theme(self, palette: ThemePalette) -> None:
        fg, bg = _tone_colors(palette, self._tone)
        self.configure(fg=fg, bg=bg)


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    icon: str


class SidebarNav(tk.Frame):
    """Modern vertical navigation rail with left music-red active bar and dirty dot indicators."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        items: Sequence[NavItem],
        on_select: Callable[[str], None],
        *,
        width: int = 204,
    ) -> None:
        super().__init__(parent, bg=palette.bg_sidebar, width=width, bd=0, highlightthickness=0)
        self.pack_propagate(False)
        self._palette = palette
        self._on_select = on_select
        self._active_key = items[0].key if items else ""
        self._dirty_keys: set[str] = set()
        self._rows: dict[str, dict[str, tk.Widget]] = {}

        # Header brand mark
        self._brand = tk.Frame(self, bg=palette.bg_sidebar, padx=16, pady=16)
        self._brand.pack(fill="x")
        self._logo = tk.Canvas(self._brand, width=28, height=28, bg=palette.bg_sidebar, highlightthickness=0, bd=0)
        self._logo.pack(side="left", padx=(0, 10))
        self._logo_circle = self._logo.create_oval(2, 2, 26, 26, fill=palette.accent, outline="")
        self._logo_note = self._logo.create_text(14, 14, text="♪", fill="#FFFFFF", font=(FONT_FAMILY, 12, "bold"))

        brand_text = tk.Frame(self._brand, bg=palette.bg_sidebar)
        brand_text.pack(side="left", fill="x")
        self._brand_title = tk.Label(
            brand_text,
            text="ncmp-auto",
            bg=palette.bg_sidebar,
            fg=palette.text_primary,
            font=(FONT_FAMILY, 11, "bold"),
            anchor="w",
        )
        self._brand_title.pack(anchor="w")
        self._brand_sub = tk.Label(
            brand_text,
            text="音乐合伙人助手",
            bg=palette.bg_sidebar,
            fg=palette.text_muted,
            font=(FONT_FAMILY, 8),
            anchor="w",
        )
        self._brand_sub.pack(anchor="w")
        self._brand_text = brand_text

        self._sep = tk.Frame(self, bg=palette.border, height=1)
        self._sep.pack(fill="x", padx=12, pady=(0, 10))

        self._list_frame = tk.Frame(self, bg=palette.bg_sidebar, padx=8)
        self._list_frame.pack(fill="x")

        for item in items:
            row = tk.Frame(self._list_frame, bg=palette.bg_sidebar, cursor="hand2")
            row.pack(fill="x", pady=2)

            indicator = tk.Frame(row, bg=palette.bg_sidebar, width=3)
            indicator.pack(side="left", fill="y", pady=4)

            icon_lbl = tk.Label(
                row,
                text=item.icon,
                bg=palette.bg_sidebar,
                fg=palette.text_secondary,
                font=(FONT_FAMILY, 10),
                width=3,
                anchor="center",
                pady=8,
            )
            icon_lbl.pack(side="left", padx=(4, 0))

            text_lbl = tk.Label(
                row,
                text=item.label,
                bg=palette.bg_sidebar,
                fg=palette.text_primary,
                font=(FONT_FAMILY, 9),
                anchor="w",
                pady=8,
            )
            text_lbl.pack(side="left", fill="x", expand=True)

            dot_lbl = tk.Label(
                row,
                text="",
                bg=palette.bg_sidebar,
                fg=palette.warning_fg,
                font=(FONT_FAMILY, 9, "bold"),
                width=2,
                anchor="center",
            )
            dot_lbl.pack(side="right", padx=(0, 6))

            self._rows[item.key] = {
                "row": row,
                "indicator": indicator,
                "icon": icon_lbl,
                "text": text_lbl,
                "dot": dot_lbl,
            }

            for w in (row, indicator, icon_lbl, text_lbl, dot_lbl):
                w.bind("<Button-1>", lambda _e, k=item.key: self._on_select(k))
                w.bind("<Enter>", lambda _e, k=item.key: self._set_hover(k, True))
                w.bind("<Leave>", lambda _e, k=item.key: self._set_hover(k, False))

        self.footer = tk.Frame(self, bg=palette.bg_sidebar, padx=14, pady=12)
        self.footer.pack(side="bottom", fill="x")
        self._footer_sep = tk.Frame(self, bg=palette.border, height=1)
        self._footer_sep.pack(side="bottom", fill="x", padx=12)

        self._refresh_all_rows()

    def _set_hover(self, key: str, hovering: bool) -> None:
        if key == self._active_key:
            return
        bg = self._palette.bg_hover if hovering else self._palette.bg_sidebar
        parts = self._rows.get(key)
        if not parts:
            return
        parts["row"].configure(bg=bg)
        parts["indicator"].configure(bg=bg)
        parts["icon"].configure(bg=bg)
        parts["text"].configure(bg=bg)
        parts["dot"].configure(bg=bg)

    def _refresh_all_rows(self) -> None:
        p = self._palette
        for key, parts in self._rows.items():
            active = key == self._active_key
            bg = p.accent_soft if active else p.bg_sidebar
            fg = p.accent if active else p.text_primary
            icon_fg = p.accent if active else p.text_secondary
            ind_bg = p.accent if active else bg
            font_spec = (FONT_FAMILY, 9, "bold") if active else (FONT_FAMILY, 9)
            parts["row"].configure(bg=bg)
            parts["indicator"].configure(bg=ind_bg)
            parts["icon"].configure(bg=bg, fg=icon_fg)
            parts["text"].configure(bg=bg, fg=fg, font=font_spec)
            parts["dot"].configure(
                bg=bg,
                fg=p.warning_fg,
                text="●" if key in self._dirty_keys else "",
            )

    def set_active(self, key: str) -> None:
        if key not in self._rows:
            return
        self._active_key = key
        self._refresh_all_rows()

    def set_dirty(self, key: str, dirty: bool) -> None:
        if dirty:
            self._dirty_keys.add(key)
        else:
            self._dirty_keys.discard(key)
        self._refresh_all_rows()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(bg=palette.bg_sidebar)
        self._brand.configure(bg=palette.bg_sidebar)
        self._brand_text.configure(bg=palette.bg_sidebar)
        self._logo.configure(bg=palette.bg_sidebar)
        self._logo.itemconfigure(self._logo_circle, fill=palette.accent)
        self._brand_title.configure(bg=palette.bg_sidebar, fg=palette.text_primary)
        self._brand_sub.configure(bg=palette.bg_sidebar, fg=palette.text_muted)
        self._sep.configure(bg=palette.border)
        self._list_frame.configure(bg=palette.bg_sidebar)
        self._footer_sep.configure(bg=palette.border)
        self.footer.configure(bg=palette.bg_sidebar)
        self._refresh_all_rows()


class EmptyStatePanel(tk.Frame):
    """Centered empty, loading, or error state panel used in charts/tables/inspect views."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: ThemePalette,
        *,
        icon: str = "○",
        title: str = "暂无数据",
        subtitle: str = "",
    ) -> None:
        super().__init__(parent, bg=palette.bg_card)
        self._inner = tk.Frame(self, bg=palette.bg_card)
        self._inner.place(relx=0.5, rely=0.5, anchor="center")
        self.icon_lbl = tk.Label(self._inner, text=icon, bg=palette.bg_card, fg=palette.text_muted, font=(FONT_FAMILY, 20))
        self.icon_lbl.pack()
        self.title_lbl = tk.Label(self._inner, text=title, bg=palette.bg_card, fg=palette.text_secondary, font=(FONT_FAMILY, 10, "bold"))
        self.title_lbl.pack(pady=(4, 2))
        self.sub_lbl = tk.Label(self._inner, text=subtitle, bg=palette.bg_card, fg=palette.text_muted, font=(FONT_FAMILY, 9), wraplength=340, justify="center")
        self.sub_lbl.pack()

    def set_content(self, title: str, subtitle: str = "", icon: str = "○") -> None:
        self.icon_lbl.configure(text=icon)
        self.title_lbl.configure(text=title)
        self.sub_lbl.configure(text=subtitle)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(bg=palette.bg_card)
        self._inner.configure(bg=palette.bg_card)
        self.icon_lbl.configure(bg=palette.bg_card, fg=palette.text_muted)
        self.title_lbl.configure(bg=palette.bg_card, fg=palette.text_secondary)
        self.sub_lbl.configure(bg=palette.bg_card, fg=palette.text_muted)


class HoverTooltip:
    """Lightweight themed tooltip window with delayed show and safe timer teardown."""

    def __init__(self, parent: tk.Misc, timers: TimerRegistry, palette: ThemePalette) -> None:
        self._parent = parent
        self._timers = timers
        self._palette = palette
        self._win: tk.Toplevel | None = None
        self._lbl: tk.Label | None = None
        self._last_text = ""
        self._timer_name = f"tooltip_{id(self)}"

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        if self._win is not None and self._lbl is not None:
            try:
                self._win.configure(bg=palette.tooltip_border)
                self._lbl.configure(bg=palette.tooltip_bg, fg=palette.tooltip_fg)
            except tk.TclError:
                pass

    def schedule(self, text: str, root_x: int, root_y: int, *, delay_ms: int = 150) -> None:
        if not text:
            self.hide()
            return
        if self._win is not None and text == self._last_text:
            self._move(root_x, root_y)
            return
        self._last_text = text
        self._timers.schedule(
            self._timer_name,
            delay_ms,
            lambda t=text, x=root_x, y=root_y: self._show_now(t, x, y),
        )

    def _move(self, root_x: int, root_y: int) -> None:
        if self._win is None:
            return
        try:
            sw = self._parent.winfo_screenwidth()
            sh = self._parent.winfo_screenheight()
            w = self._win.winfo_reqwidth()
            h = self._win.winfo_reqheight()
            x = min(max(0, root_x + 14), max(0, sw - w - 12))
            y = min(max(0, root_y + 18), max(0, sh - h - 12))
            self._win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _show_now(self, text: str, root_x: int, root_y: int) -> None:
        if self._timers.closed:
            return
        p = self._palette
        if self._win is None or not self._win.winfo_exists():
            win = tk.Toplevel(self._parent)
            win.wm_overrideredirect(True)
            win.configure(bg=p.tooltip_border)
            try:
                win.attributes("-topmost", True)
            except tk.TclError:
                pass
            lbl = tk.Label(
                win,
                text=text,
                justify="left",
                bg=p.tooltip_bg,
                fg=p.tooltip_fg,
                font=(FONT_FAMILY, 8),
                padx=10,
                pady=6,
                wraplength=320,
            )
            lbl.pack(padx=1, pady=1)
            self._win = win
            self._lbl = lbl
        else:
            assert self._lbl is not None
            self._lbl.configure(text=text, bg=p.tooltip_bg, fg=p.tooltip_fg)
        self._win.update_idletasks()
        self._move(root_x, root_y)

    def hide(self) -> None:
        self._last_text = ""
        self._timers.cancel(self._timer_name)
        if self._win is not None:
            try:
                self._win.destroy()
            except tk.TclError:
                pass
            self._win = None
            self._lbl = None


class ToastManager:
    """Non-blocking bottom-right toast banner for operation feedback."""

    def __init__(self, parent: tk.Misc, timers: TimerRegistry, palette: ThemePalette) -> None:
        self._parent = parent
        self._timers = timers
        self._palette = palette
        self._frame: tk.Frame | None = None
        self._accent: tk.Frame | None = None
        self._label: tk.Label | None = None
        self._timer_name = f"toast_{id(self)}"
        self._current_tone = "info"

    def show(self, message: str, *, tone: str = "info", duration_ms: int = 3200) -> None:
        if self._timers.closed:
            return
        self._current_tone = tone if tone in BADGE_TONES else "info"
        fg, bg = _tone_colors(self._palette, self._current_tone)

        if self._frame is None:
            self._frame = tk.Frame(self._parent, bg=self._palette.border_strong, bd=0)
            inner = tk.Frame(self._frame, bg=bg, bd=0)
            inner.pack(fill="both", expand=True, padx=1, pady=1)
            self._accent = tk.Frame(inner, bg=fg, width=4)
            self._accent.pack(side="left", fill="y")
            self._label = tk.Label(
                inner,
                text=message,
                bg=bg,
                fg=fg,
                font=(FONT_FAMILY, 9),
                padx=12,
                pady=8,
                wraplength=360,
                justify="left",
            )
            self._label.pack(side="left")
            self._label.bind("<Button-1>", lambda _e: self.hide())
        else:
            assert self._label is not None and self._accent is not None
            self._frame.configure(bg=self._palette.border_strong)
            self._label.master.configure(bg=bg)  # type: ignore[union-attr]
            self._accent.configure(bg=fg)
            self._label.configure(text=message, bg=bg, fg=fg)

        self._frame.place(relx=1.0, rely=1.0, x=-20, y=-18, anchor="se")
        self._frame.lift()
        self._timers.schedule(self._timer_name, duration_ms, self.hide)

    def hide(self) -> None:
        self._timers.cancel(self._timer_name)
        if self._frame is not None:
            try:
                self._frame.place_forget()
            except tk.TclError:
                pass

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        if self._frame is not None and self._label is not None and self._accent is not None:
            fg, bg = _tone_colors(palette, self._current_tone)
            self._frame.configure(bg=palette.border_strong)
            self._label.master.configure(bg=bg)  # type: ignore[union-attr]
            self._accent.configure(bg=fg)
            self._label.configure(bg=bg, fg=fg)
