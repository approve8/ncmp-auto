"""Modular Tkinter + ttk desktop UI package for `ncmp-auto`."""

from __future__ import annotations

from .lifecycle import QueueLogHandler, TimerRegistry, UiDispatcher
from .prefs import UiPreferences, clamp_window_geometry, load_ui_prefs, save_ui_prefs
from .theme import ThemeManager, ThemePalette, get_palette

__all__ = [
    "QueueLogHandler",
    "ThemeManager",
    "ThemePalette",
    "TimerRegistry",
    "UiDispatcher",
    "UiPreferences",
    "clamp_window_geometry",
    "get_palette",
    "load_ui_prefs",
    "save_ui_prefs",
]
