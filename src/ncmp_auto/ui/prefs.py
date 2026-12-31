"""Persistent UI preferences (theme mode and window geometry) stored in `<data_dir>/ui_prefs.json`."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from ..config import atomic_write_text

PREFS_FILENAME = "ui_prefs.json"
DEFAULT_MIN_WIDTH = 840
DEFAULT_MIN_HEIGHT = 560
DEFAULT_WIDTH = 1180
DEFAULT_HEIGHT = 760


@dataclass
class UiPreferences:
    theme: str = "light"  # "light" | "dark"
    remember_geometry: bool = True
    window_width: int = DEFAULT_WIDTH
    window_height: int = DEFAULT_HEIGHT
    window_x: int | None = None
    window_y: int | None = None
    last_page: str = "dashboard"
    history_page_size: int = 100
    skip_onboarding: bool = False


def prefs_path_for(data_dir: str | Path) -> Path:
    return Path(data_dir) / PREFS_FILENAME


def clamp_window_geometry(
    width: int,
    height: int,
    x: int | None,
    y: int | None,
    screen_w: int,
    screen_h: int,
    *,
    min_w: int = DEFAULT_MIN_WIDTH,
    min_h: int = DEFAULT_MIN_HEIGHT,
) -> tuple[int, int, int, int]:
    """Clamp saved window dimensions and position so the window stays visible on-screen."""
    sw = max(min_w, int(screen_w))
    sh = max(min_h, int(screen_h))
    w = max(min_w, min(int(width), sw))
    h = max(min_h, min(int(height), max(min_h, sh - 40)))

    if x is None or y is None:
        pos_x = max((sw - w) // 2, 0)
        pos_y = max((sh - h) // 2, 0)
    else:
        pos_x = max(0, min(int(x), max(0, sw - min(w, 240))))
        pos_y = max(0, min(int(y), max(0, sh - min(h, 160))))
    return w, h, pos_x, pos_y


def load_ui_prefs(data_dir: str | Path) -> UiPreferences:
    """Load UI preferences safely; silently falls back to defaults on missing/corrupt files."""
    path = prefs_path_for(data_dir)
    if not path.is_file():
        return UiPreferences()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return UiPreferences()
    except Exception:
        return UiPreferences()

    theme = str(raw.get("theme") or "light").lower()
    if theme not in {"light", "dark"}:
        theme = "light"
    remember = bool(raw.get("remember_geometry", True))

    def _safe_int(val: object, default: int) -> int:
        try:
            return int(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    w = max(DEFAULT_MIN_WIDTH, _safe_int(raw.get("window_width"), DEFAULT_WIDTH))
    h = max(DEFAULT_MIN_HEIGHT, _safe_int(raw.get("window_height"), DEFAULT_HEIGHT))
    raw_x = raw.get("window_x")
    raw_y = raw.get("window_y")
    x = _safe_int(raw_x, 0) if isinstance(raw_x, (int, float)) and not isinstance(raw_x, bool) else None
    y = _safe_int(raw_y, 0) if isinstance(raw_y, (int, float)) and not isinstance(raw_y, bool) else None
    page_size = _safe_int(raw.get("history_page_size"), 100)
    if page_size not in {50, 100, 200, 500}:
        page_size = 100
    last_page = str(raw.get("last_page") or "dashboard").strip() or "dashboard"
    return UiPreferences(
        theme=theme,
        remember_geometry=remember,
        window_width=w,
        window_height=h,
        window_x=x,
        window_y=y,
        last_page=last_page,
        history_page_size=page_size,
        skip_onboarding=bool(raw.get("skip_onboarding", False)),
    )


def save_ui_prefs(data_dir: str | Path, prefs: UiPreferences) -> bool:
    """Atomically save UI preferences; returns False instead of crashing on I/O errors."""
    path = prefs_path_for(data_dir)
    try:
        atomic_write_text(path, json.dumps(asdict(prefs), ensure_ascii=False, indent=2))
        return True
    except Exception:
        return False
