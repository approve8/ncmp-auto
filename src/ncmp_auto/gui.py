"""Backward-compatible facade & entry point for the modular `ncmp-auto` desktop GUI.

Preserves all original imports (`NcmpGuiApp`, `QueueLogHandler`, `QrLoginDialog`,
`CookieLoginDialog`, `CookieManagerDialog`, `launch_gui`, `main`) and hookable
attributes (`messagebox`, `filedialog`, `simpledialog`, `extract_cookie_via_browser`)
so existing BAT launchers, `gui.pyw`, CLI commands, and unit tests work unchanged.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from typing import Sequence

if __package__ in (None, ""):
    _src_dir = str(Path(__file__).resolve().parents[1])
    if _src_dir not in sys.path:
        sys.path.insert(0, _src_dir)
    __package__ = "ncmp_auto"

from .cookie_extractor import extract_cookie_via_browser
from .ui.app import NcmpGuiApp, launch_gui
from .ui.dialogs import CookieLoginDialog, CookieManagerDialog, QrLoginDialog
from .ui.lifecycle import QueueLogHandler

__all__ = [
    "CookieLoginDialog",
    "CookieManagerDialog",
    "NcmpGuiApp",
    "QrLoginDialog",
    "QueueLogHandler",
    "extract_cookie_via_browser",
    "filedialog",
    "launch_gui",
    "main",
    "messagebox",
    "simpledialog",
]


_CLI_SUBCOMMANDS = frozenset(
    {
        "run",
        "login",
        "refresh",
        "status",
        "accounts",
        "stats",
        "inspect",
        "gui",
        "autostart",
        "schedule",
        "state-recover",
        "notify-test",
    }
)


def main(argv: Sequence[str] | None = None) -> int:
    eff_argv = list(sys.argv[1:] if argv is None else argv)
    if eff_argv and eff_argv[0] in _CLI_SUBCOMMANDS:
        from .cli import main as cli_main

        return cli_main(eff_argv)
    parser = argparse.ArgumentParser(prog="ncmp-auto-gui", description="网易云音乐-音乐合伙人桌面图形界面")
    parser.add_argument("--config", default=None, help="配置文件路径（默认: config/setting.yaml）")
    parser.add_argument("--debug", action="store_true", help="启用 DEBUG 级别日志")
    parser.add_argument("--auto-run", action="store_true", help="启动后自动开始评分任务")
    parser.add_argument("--auto-close", action="store_true", help="任务正常完成后自动关闭窗口")
    parser.add_argument("--startup-delay", type=int, default=0, help="自启后等待联网秒数（默认 0）")
    parser.add_argument("--all-accounts", action="store_true", help="启动后顺序评定全部已保存账号")
    args = parser.parse_args(eff_argv)
    return launch_gui(
        config_path=args.config,
        debug=args.debug,
        auto_run=args.auto_run,
        auto_close=args.auto_close,
        startup_delay_sec=args.startup_delay,
        all_accounts=args.all_accounts,
    )


if __name__ == "__main__":
    raise SystemExit(main())
