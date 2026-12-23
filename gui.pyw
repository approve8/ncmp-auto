"""Windows no-console double-click launcher for the `ncmp-auto` desktop GUI.

Writes startup tracebacks to `logs/gui_crash.log` and shows a native Windows error
dialog so failures are never silently swallowed under `pythonw.exe`.
"""

from __future__ import annotations

import ctypes
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parent
_SRC_DIR = _PROJECT_DIR / "src"
_CST = timezone(timedelta(hours=8))


def _report_fatal(exc: BaseException) -> None:
    tb_text = traceback.format_exc()
    log_path = _PROJECT_DIR / "logs" / "gui_crash.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(tz=_CST).strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n[{ts}] Python: {sys.executable}\n{tb_text}\n")
    except Exception:
        pass

    msg = (
        f"ncmp-auto 图形界面启动失败：\n\n"
        f"{type(exc).__name__}: {exc}\n\n"
        f"当前 Python：{sys.executable}\n\n"
        f"建议操作：\n"
        f"1. 优先双击项目根目录的“启动图形界面.bat”自动选择可用环境；\n"
        f"2. 或在终端执行：pip install -r requirements.txt\n"
        f"详细报错已写入：{log_path}"
    )
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, msg, "ncmp-auto 启动失败", 0x10)
            return
        except Exception:
            pass
    sys.stderr.write(msg + "\n")


def _main() -> int:
    os.chdir(_PROJECT_DIR)
    if str(_SRC_DIR) not in sys.path:
        sys.path.insert(0, str(_SRC_DIR))
    from ncmp_auto.gui import main as gui_main

    return gui_main(sys.argv[1:])


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except SystemExit:
        raise
    except Exception as exc:
        _report_fatal(exc)
        raise SystemExit(1)
