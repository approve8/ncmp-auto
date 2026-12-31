"""Convenience entry point allowing `python main.py ...` without editable install."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parent
_SRC_DIR = _PROJECT_DIR / "src"
_PATH_FLAGS = frozenset({"--config", "--export-csv", "--save-qr"})


def _normalize_cli_paths(argv: list[str], orig_cwd: Path) -> list[str]:
    result: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in _PATH_FLAGS and i + 1 < len(argv):
            val = argv[i + 1]
            if val and not Path(val).is_absolute():
                val = str((orig_cwd / val).resolve())
            result.extend([arg, val])
            i += 2
            continue
        matched = False
        for flag in _PATH_FLAGS:
            prefix = f"{flag}="
            if arg.startswith(prefix):
                val = arg[len(prefix) :]
                if val and not Path(val).is_absolute():
                    val = str((orig_cwd / val).resolve())
                result.append(f"{prefix}{val}")
                matched = True
                break
        if not matched:
            result.append(arg)
        i += 1
    return result


if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ncmp_auto.cli import main  # noqa: E402

if __name__ == "__main__":
    orig_cwd = Path.cwd()
    norm_argv = _normalize_cli_paths(sys.argv[1:], orig_cwd)
    os.chdir(_PROJECT_DIR)
    raise SystemExit(main(norm_argv))
