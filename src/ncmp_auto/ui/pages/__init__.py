"""Modular page builders for `ncmp-auto` desktop GUI."""

from __future__ import annotations

from .accounts import AccountsPage
from .calendar_page import CalendarPage
from .dashboard import DashboardPage
from .diagnostics_page import DiagnosticsPage
from .history_page import HistoryPage
from .schedule_page import SchedulePage
from .settings_page import SettingsPage
from .stats_page import StatsPage

__all__ = [
    "AccountsPage",
    "CalendarPage",
    "DashboardPage",
    "DiagnosticsPage",
    "HistoryPage",
    "SchedulePage",
    "SettingsPage",
    "StatsPage",
]
