"""Pure Tkinter Canvas vector charts (daily stacked bar & score trend line) with hover tooltips."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from typing import Sequence

from .lifecycle import TimerRegistry
from .theme import FONT_FAMILY, ThemePalette
from .widgets import HoverTooltip


@dataclass(frozen=True)
class DailyBarPoint:
    date_str: str
    base_count: int
    extra_count: int
    dry_count: int = 0


@dataclass(frozen=True)
class ScoreLinePoint:
    week_id: str
    weekly_score: float | None
    period_score: float | None


class DailyTrendChart(tk.Canvas):
    """Responsive stacked bar chart for daily base / extra / dry-run evaluation counts."""

    def __init__(self, parent: tk.Misc, palette: ThemePalette, timers: TimerRegistry, height: int = 210) -> None:
        super().__init__(
            parent,
            height=height,
            bg=palette.bg_card,
            highlightthickness=0,
            borderwidth=0,
        )
        self._palette = palette
        self._tooltip = HoverTooltip(self, timers, palette)
        self._points: list[DailyBarPoint] = []
        self._hit_boxes: list[tuple[float, float, float, float, DailyBarPoint]] = []
        self._last_size: tuple[int, int] = (0, 0)
        self.bind("<Configure>", self._on_resize)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._tooltip.hide())

    def set_data(self, points: Sequence[DailyBarPoint]) -> None:
        self._points = list(points)
        self.redraw()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(bg=palette.bg_card)
        self._tooltip.apply_theme(palette)
        self.redraw()

    def hide_tooltip(self) -> None:
        self._tooltip.hide()

    def _on_resize(self, event: tk.Event) -> None:
        size = (int(event.width), int(event.height))
        if size == self._last_size or size[0] < 80 or size[1] < 80:
            return
        self._last_size = size
        self.redraw()

    def _on_motion(self, event: tk.Event) -> None:
        for x0, y0, x1, y1, pt in self._hit_boxes:
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                total_real = pt.base_count + pt.extra_count
                lines = [
                    pt.date_str,
                    f"正式评定：{total_real} 首（基础 {pt.base_count} / 额外 {pt.extra_count}）",
                ]
                if pt.dry_count > 0:
                    lines.append(f"演练记录：{pt.dry_count} 次")
                self._tooltip.schedule("\n".join(lines), event.x_root, event.y_root, delay_ms=80)
                return
        self._tooltip.hide()

    def redraw(self) -> None:
        self.delete("all")
        self._hit_boxes = []
        p = self._palette
        w = max(self.winfo_width(), 320)
        h = max(self.winfo_height(), 180)

        if not self._points:
            self.create_text(
                w / 2.0,
                h / 2.0 - 8,
                text="暂无每日评定趋势数据",
                fill=p.text_secondary,
                font=(FONT_FAMILY, 10, "bold"),
            )
            self.create_text(
                w / 2.0,
                h / 2.0 + 14,
                text="完成评定或勾选“包含演练记录”后自动生成",
                fill=p.text_muted,
                font=(FONT_FAMILY, 8),
            )
            return

        pad_l, pad_r, pad_t, pad_b = 38.0, 16.0, 26.0, 34.0
        plot_w = max(80.0, w - pad_l - pad_r)
        plot_h = max(60.0, h - pad_t - pad_b)

        # Legend
        lx = pad_l
        for color, text in (
            (p.chart_base, "基础"),
            (p.chart_extra, "额外"),
            (p.chart_dry, "演练"),
        ):
            self.create_rectangle(lx, 7, lx + 10, 15, fill=color, outline="")
            self.create_text(lx + 15, 11, text=text, fill=p.text_secondary, font=(FONT_FAMILY, 8), anchor="w")
            lx += 52

        max_val = max(
            1,
            max(pt.base_count + pt.extra_count + pt.dry_count for pt in self._points),
        )
        # Round y-axis max up neatly
        if max_val <= 5:
            y_max = 5
        elif max_val <= 10:
            y_max = 10
        elif max_val <= 20:
            y_max = 20
        else:
            step = 10 if max_val <= 50 else 20
            y_max = ((max_val + step - 1) // step) * step

        for i in range(5):
            val = y_max * i / 4.0
            y = pad_t + plot_h - (plot_h * i / 4.0)
            self.create_line(pad_l, y, pad_l + plot_w, y, fill=p.chart_grid, width=1)
            self.create_text(pad_l - 6, y, text=f"{int(round(val))}", fill=p.text_muted, font=(FONT_FAMILY, 8), anchor="e")

        n = len(self._points)
        slot_w = plot_w / max(1, n)
        bar_w = max(4.0, min(28.0, slot_w * 0.62))
        label_step = max(1, (n + 9) // 10)

        for idx, pt in enumerate(self._points):
            cx = pad_l + idx * slot_w + slot_w / 2.0
            x0 = cx - bar_w / 2.0
            x1 = cx + bar_w / 2.0
            y_cur = pad_t + plot_h

            if pt.base_count > 0:
                bh = (pt.base_count / y_max) * plot_h
                self.create_rectangle(x0, y_cur - bh, x1, y_cur, fill=p.chart_base, outline="")
                y_cur -= bh
            if pt.extra_count > 0:
                eh = (pt.extra_count / y_max) * plot_h
                self.create_rectangle(x0, y_cur - eh, x1, y_cur, fill=p.chart_extra, outline="")
                y_cur -= eh
            if pt.dry_count > 0:
                dh = (pt.dry_count / y_max) * plot_h
                self.create_rectangle(x0, y_cur - dh, x1, y_cur, fill=p.chart_dry, outline="")
                y_cur -= dh

            if idx % label_step == 0 or idx == n - 1:
                self.create_text(
                    cx,
                    pad_t + plot_h + 14,
                    text=pt.date_str[5:],
                    fill=p.text_muted,
                    font=(FONT_FAMILY, 8),
                    anchor="center",
                )

            self._hit_boxes.append((pad_l + idx * slot_w, pad_t, pad_l + (idx + 1) * slot_w, pad_t + plot_h, pt))


class ScoreTrendChart(tk.Canvas):
    """Responsive line chart for persisted official weekly/period score snapshots only."""

    def __init__(self, parent: tk.Misc, palette: ThemePalette, timers: TimerRegistry, height: int = 210) -> None:
        super().__init__(
            parent,
            height=height,
            bg=palette.bg_card,
            highlightthickness=0,
            borderwidth=0,
        )
        self._palette = palette
        self._tooltip = HoverTooltip(self, timers, palette)
        self._points: list[ScoreLinePoint] = []
        self._hit_points: list[tuple[float, float, ScoreLinePoint]] = []
        self._last_size: tuple[int, int] = (0, 0)
        self.bind("<Configure>", self._on_resize)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._tooltip.hide())

    def set_data(self, points: Sequence[ScoreLinePoint]) -> None:
        self._points = [
            pt for pt in points if (pt.weekly_score is not None or pt.period_score is not None)
        ]
        self.redraw()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(bg=palette.bg_card)
        self._tooltip.apply_theme(palette)
        self.redraw()

    def hide_tooltip(self) -> None:
        self._tooltip.hide()

    def _on_resize(self, event: tk.Event) -> None:
        size = (int(event.width), int(event.height))
        if size == self._last_size or size[0] < 80 or size[1] < 80:
            return
        self._last_size = size
        self.redraw()

    def _on_motion(self, event: tk.Event) -> None:
        best: tuple[float, ScoreLinePoint] | None = None
        for px, _py, pt in self._hit_points:
            dist = abs(event.x - px)
            if dist <= 22 and (best is None or dist < best[0]):
                best = (dist, pt)
        if best is not None:
            pt = best[1]
            lines = [f"周次：{pt.week_id}"]
            lines.append(f"本周积分：{pt.weekly_score:g}" if pt.weekly_score is not None else "本周积分：暂无数据")
            lines.append(f"本期累计：{pt.period_score:g}" if pt.period_score is not None else "本期累计：暂无数据")
            self._tooltip.schedule("\n".join(lines), event.x_root, event.y_root, delay_ms=80)
            return
        self._tooltip.hide()

    def redraw(self) -> None:
        self.delete("all")
        self._hit_points = []
        p = self._palette
        w = max(self.winfo_width(), 320)
        h = max(self.winfo_height(), 180)

        if not self._points:
            self.create_text(
                w / 2.0,
                h / 2.0 - 8,
                text="暂无历史积分快照数据",
                fill=p.text_secondary,
                font=(FONT_FAMILY, 10, "bold"),
            )
            self.create_text(
                w / 2.0,
                h / 2.0 + 14,
                text="仅展示接口真实返回的各周积分快照，不推测历史积分",
                fill=p.text_muted,
                font=(FONT_FAMILY, 8),
            )
            return

        pad_l, pad_r, pad_t, pad_b = 44.0, 20.0, 26.0, 34.0
        plot_w = max(80.0, w - pad_l - pad_r)
        plot_h = max(60.0, h - pad_t - pad_b)

        # Legend
        lx = pad_l
        for color, text in (
            (p.chart_weekly, "本周积分"),
            (p.chart_period, "本期累计"),
        ):
            self.create_line(lx, 11, lx + 14, 11, fill=color, width=2)
            self.create_oval(lx + 4, 8, lx + 10, 14, fill=color, outline="")
            self.create_text(lx + 19, 11, text=text, fill=p.text_secondary, font=(FONT_FAMILY, 8), anchor="w")
            lx += 78

        vals = [
            v
            for pt in self._points
            for v in (pt.weekly_score, pt.period_score)
            if v is not None
        ]
        y_min = 0.0
        y_max = max(10.0, max(vals) * 1.15)
        for i in range(5):
            val = y_min + (y_max - y_min) * i / 4.0
            y = pad_t + plot_h - (plot_h * i / 4.0)
            self.create_line(pad_l, y, pad_l + plot_w, y, fill=p.chart_grid, width=1)
            self.create_text(pad_l - 6, y, text=f"{int(round(val))}", fill=p.text_muted, font=(FONT_FAMILY, 8), anchor="e")

        n = len(self._points)
        xs = [
            (pad_l + plot_w / 2.0) if n == 1 else (pad_l + plot_w * idx / (n - 1))
            for idx in range(n)
        ]

        def _draw_series(attr: str, color: str) -> None:
            coords: list[tuple[float, float, float]] = []
            for idx, pt in enumerate(self._points):
                val = getattr(pt, attr)
                if val is None:
                    continue
                x = xs[idx]
                y = pad_t + plot_h - ((float(val) - y_min) / (y_max - y_min)) * plot_h
                coords.append((x, y, float(val)))
            if len(coords) >= 2:
                flat: list[float] = []
                for x, y, _v in coords:
                    flat.extend((x, y))
                self.create_line(*flat, fill=color, width=2, smooth=False)
            for x, y, val in coords:
                self.create_oval(x - 3.5, y - 3.5, x + 3.5, y + 3.5, fill=color, outline=p.bg_card, width=1.5)
                if n <= 8:
                    self.create_text(x, y - 10, text=f"{val:g}", fill=color, font=(FONT_FAMILY, 7, "bold"))

        _draw_series("period_score", p.chart_period)
        _draw_series("weekly_score", p.chart_weekly)

        label_step = max(1, (n + 6) // 7)
        for idx, pt in enumerate(self._points):
            x = xs[idx]
            self._hit_points.append((x, pad_t + plot_h / 2.0, pt))
            if idx % label_step == 0 or idx == n - 1:
                short_w = pt.week_id.replace("20", "", 1) if pt.week_id.startswith("20") else pt.week_id
                self.create_text(x, pad_t + plot_h + 14, text=short_w, fill=p.text_muted, font=(FONT_FAMILY, 8))
