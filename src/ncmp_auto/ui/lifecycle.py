"""Thread-safe UI dispatcher, timer registry, redacted log handler, and shared UI helpers."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox
from typing import Callable

from ..logger import CST
from ..privacy import RedactingFilter, redact_sensitive_text


class _GUICSTFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=CST)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime("%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        return redact_sensitive_text(super().format(record))


class QueueLogHandler(logging.Handler):
    """Thread-safe logging handler that pushes redacted formatted records into a Queue."""

    def __init__(self, log_queue: queue.Queue[tuple[str, str]]) -> None:
        super().__init__()
        self.log_queue = log_queue
        self.setFormatter(_GUICSTFormatter("[%(asctime)s] [%(levelname)s] %(message)s"))
        self.addFilter(RedactingFilter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = redact_sensitive_text(self.format(record))
            self.log_queue.put_nowait((record.levelname, msg))
        except Exception:
            self.handleError(record)


class TimerRegistry:
    """Tracks Tk `after()` ids by logical name and cancels all cleanly on window close."""

    def __init__(self, widget: tk.Misc) -> None:
        self._widget = widget
        self._closed = False
        self._ids: dict[str, str] = {}

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_names(self) -> list[str]:
        return list(self._ids.keys())

    def schedule(self, name: str, delay_ms: int, callback: Callable[[], None]) -> str | None:
        """Schedule (or reschedule) a named one-shot callback on the Tk main thread."""
        if self._closed:
            return None
        self.cancel(name)

        def _wrapped() -> None:
            self._ids.pop(name, None)
            if self._closed:
                return
            try:
                callback()
            except (tk.TclError, RuntimeError):
                pass

        try:
            timer_id = self._widget.after(max(0, int(delay_ms)), _wrapped)
        except (tk.TclError, RuntimeError):
            return None
        self._ids[name] = timer_id
        return timer_id

    def cancel(self, name: str) -> None:
        timer_id = self._ids.pop(name, None)
        if timer_id is None:
            return
        try:
            self._widget.after_cancel(timer_id)
        except (tk.TclError, RuntimeError):
            pass

    def cancel_all(self) -> None:
        self._closed = True
        for timer_id in list(self._ids.values()):
            try:
                self._widget.after_cancel(timer_id)
            except (tk.TclError, RuntimeError):
                pass
        self._ids.clear()


class UiDispatcher:
    """Lock-free queue ensuring all Tkinter widget mutations happen on the main thread."""

    def __init__(self) -> None:
        self._closed = threading.Event()
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        self._closed.set()
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def post(self, fn: Callable[[], None]) -> None:
        if self._closed.is_set():
            return
        self._queue.put(fn)

    def drain(self) -> int:
        executed = 0
        while not self._closed.is_set():
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
                executed += 1
            except (tk.TclError, RuntimeError):
                pass
        return executed


def open_directory(path: Path) -> None:
    target = path.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def safe_copy(
    widget: tk.Misc,
    text: str,
    title: str = "提示",
    notice: str = "已复制到剪贴板",
    *,
    show_popup: bool = True,
) -> None:
    widget.clipboard_clear()
    widget.clipboard_append(text)
    widget.update_idletasks()
    if show_popup:
        messagebox.showinfo(title, notice, parent=widget.winfo_toplevel())


def rounded_rect_points(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    radius: float = 8.0,
) -> list[float]:
    """Return polygon coordinates for `canvas.create_polygon(..., smooth=True)`."""
    r = max(0.0, min(float(radius), (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    return [
        x0 + r, y0,
        x1 - r, y0,
        x1, y0,
        x1, y0 + r,
        x1, y1 - r,
        x1, y1,
        x1 - r, y1,
        x0 + r, y1,
        x0, y1,
        x0, y1 - r,
        x0, y0 + r,
        x0, y0,
    ]
