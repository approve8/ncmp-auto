"""One-click Windows Task Scheduler integration (no admin/UAC elevation required)."""

from __future__ import annotations

import csv
import io
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .storage import now_cst

TASK_NAME = "NcmpAutoScore"
AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "NcmpAutoScore"
_ALL_ACCOUNTS_FLAG = "--all-accounts"
_TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_JITTER_RE = re.compile(r"--jitter\s+(\d+)")
_STARTUP_DELAY_RE = re.compile(r"--startup-delay\s+(\d+)")


class SchedulerError(RuntimeError):
    """Raised when querying, creating, or deleting the Windows scheduled task fails."""


@dataclass
class ScheduleStatus:
    installed: bool
    enabled: bool = False
    task_name: str = TASK_NAME
    daily_time: str = ""
    next_run: str = ""
    last_run: str = ""
    last_result: str = ""
    status_text: str = "未开启"
    jitter_sec: int = 300
    catch_up_missed: bool = True
    all_accounts: bool = False
    command: str = ""
    arguments: str = ""


@dataclass
class AutostartStatus:
    enabled: bool
    mode: str = ""  # "gui" | "silent" | ""
    delay_sec: int = 25
    auto_close: bool = True
    all_accounts: bool = False
    command: str = ""


def validate_daily_time(daily_time: str) -> tuple[int, int]:
    """Validate strict `HH:MM` 24-hour time string and return `(hour, minute)`."""
    raw = (daily_time or "").strip()
    match = re.fullmatch(r"(\d{1,2}):(\d{1,2})", raw)
    if not match:
        raise ValueError(f"时间格式无效：{daily_time!r}，请使用 HH:MM（例如 09:30）")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间超出范围：{daily_time!r}（小时 0~23，分钟 0~59）")
    return hour, minute


def is_frozen_bundle() -> bool:
    """Return True when running from a PyInstaller frozen executable."""
    return bool(getattr(sys, "frozen", False))


def resolve_silent_python(executable: str | None = None) -> Path:
    """Prefer sibling `pythonw.exe` in source mode, or the exe itself in frozen mode."""
    if executable is None and is_frozen_bundle():
        return Path(sys.executable).resolve()
    py_path = Path(executable or sys.executable).resolve()
    sibling_w = py_path.with_name("pythonw.exe")
    if sibling_w.is_file():
        return sibling_w
    return py_path


def default_project_dir() -> Path:
    """Return the repository root directory (or executable folder when frozen)."""
    if is_frozen_bundle():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def build_task_xml(
    daily_time: str,
    project_dir: Path,
    pythonw_path: Path,
    *,
    jitter_sec: int = 300,
    config_path: Path | None = None,
    catch_up_missed: bool = True,
    all_accounts: bool = False,
    frozen: bool | None = None,
) -> str:
    """Build Windows Task Scheduler 1.2 XML for a least-privilege daily silent run."""
    hour, minute = validate_daily_time(daily_time)
    today_str = now_cst().strftime("%Y-%m-%d")
    start_boundary = f"{today_str}T{hour:02d}:{minute:02d}:00"

    use_frozen = is_frozen_bundle() if frozen is None else bool(frozen)
    safe_jitter = max(0, int(jitter_sec))
    if use_frozen:
        arg_parts = ["run", "--jitter", str(safe_jitter)]
    else:
        main_script = (project_dir / "main.py").resolve()
        arg_parts = [f'"{main_script}"', "run", "--jitter", str(safe_jitter)]
    if all_accounts:
        arg_parts.append(_ALL_ACCOUNTS_FLAG)
    if config_path is not None:
        arg_parts.extend(["--config", f'"{config_path.resolve()}"'])
    arguments = " ".join(arg_parts)

    start_when_avail = "true" if catch_up_missed else "false"
    desc = "ncmp-auto 网易云音乐合伙人每日自动评定任务（无窗口静默运行）"

    return (
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        f'<Task version="1.2" xmlns="{_TASK_NS}">\r\n'
        "  <RegistrationInfo>\r\n"
        f"    <Description>{xml_escape(desc)}</Description>\r\n"
        "  </RegistrationInfo>\r\n"
        "  <Triggers>\r\n"
        "    <CalendarTrigger>\r\n"
        f"      <StartBoundary>{xml_escape(start_boundary)}</StartBoundary>\r\n"
        "      <Enabled>true</Enabled>\r\n"
        "      <ScheduleByDay>\r\n"
        "        <DaysInterval>1</DaysInterval>\r\n"
        "      </ScheduleByDay>\r\n"
        "    </CalendarTrigger>\r\n"
        "  </Triggers>\r\n"
        "  <Principals>\r\n"
        '    <Principal id="Author">\r\n'
        "      <LogonType>InteractiveToken</LogonType>\r\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\r\n"
        "    </Principal>\r\n"
        "  </Principals>\r\n"
        "  <Settings>\r\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\r\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\r\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\r\n"
        f"    <StartWhenAvailable>{start_when_avail}</StartWhenAvailable>\r\n"
        "    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>\r\n"
        "    <IdleSettings>\r\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\r\n"
        "      <RestartOnIdle>false</RestartOnIdle>\r\n"
        "    </IdleSettings>\r\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\r\n"
        "    <Enabled>true</Enabled>\r\n"
        "    <Hidden>false</Hidden>\r\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\r\n"
        "    <WakeToRun>false</WakeToRun>\r\n"
        "    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>\r\n"
        "    <Priority>7</Priority>\r\n"
        "  </Settings>\r\n"
        '  <Actions Context="Author">\r\n'
        "    <Exec>\r\n"
        f"      <Command>{xml_escape(str(pythonw_path.resolve()))}</Command>\r\n"
        f"      <Arguments>{xml_escape(arguments)}</Arguments>\r\n"
        f"      <WorkingDirectory>{xml_escape(str(project_dir.resolve()))}</WorkingDirectory>\r\n"
        "    </Exec>\r\n"
        "  </Actions>\r\n"
        "</Task>\r\n"
    )


def _decode_windows_output(raw: bytes | None) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _run_schtasks(args: list[str]) -> subprocess.CompletedProcess[str]:
    if sys.platform != "win32":
        raise SchedulerError("当前仅支持在 Windows 系统上管理任务计划程序。")
    cmd = ["schtasks", *args]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        creationflags=creationflags,
        timeout=15,
    )
    return subprocess.CompletedProcess(
        args=cmd,
        returncode=proc.returncode,
        stdout=_decode_windows_output(proc.stdout),
        stderr=_decode_windows_output(proc.stderr),
    )


def _xml_find_text(root: ET.Element, path: str) -> str:
    ns = {"t": _TASK_NS}
    elem = root.find(path, ns)
    if elem is None:
        # Fallback for unnamespaced XML fragments
        plain_path = path.replace("t:", "")
        elem = root.find(plain_path)
    return (elem.text or "").strip() if elem is not None else ""


def _parse_task_csv(csv_text: str) -> dict[str, str]:
    text = csv_text.strip()
    if not text:
        return {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        if isinstance(row, dict):
            return {str(k or "").strip(): str(v or "").strip() for k, v in row.items()}
    return {}


def _pick_csv_field(row: dict[str, str], *candidates: str) -> str:
    for key in candidates:
        if key in row and row[key]:
            return row[key]
    lower_map = {k.lower(): v for k, v in row.items()}
    for key in candidates:
        val = lower_map.get(key.lower())
        if val:
            return val
    return ""


def query_daily_task(task_name: str = TASK_NAME) -> ScheduleStatus:
    """Query current installation and runtime status of the daily Windows task."""
    if sys.platform != "win32":
        return ScheduleStatus(installed=False, task_name=task_name, status_text="仅支持 Windows")

    xml_proc = _run_schtasks(["/Query", "/TN", task_name, "/XML"])
    if xml_proc.returncode != 0:
        return ScheduleStatus(installed=False, enabled=False, task_name=task_name, status_text="未开启")

    status = ScheduleStatus(installed=True, enabled=True, task_name=task_name, status_text="已开启")
    try:
        xml_text = xml_proc.stdout.lstrip("\ufeff").strip()
        # Strip explicit encoding attribute so ET.fromstring parses Python str cleanly
        xml_text = re.sub(r'encoding=["\'][^"\']+["\']', 'encoding="UTF-8"', xml_text, count=1)
        root = ET.fromstring(xml_text)

        start_boundary = _xml_find_text(root, ".//t:CalendarTrigger/t:StartBoundary")
        if "T" in start_boundary:
            time_part = start_boundary.split("T", 1)[1]
            status.daily_time = time_part[:5]

        enabled_str = _xml_find_text(root, "./t:Settings/t:Enabled").lower()
        if enabled_str in {"true", "false"}:
            status.enabled = enabled_str == "true"

        catch_up_str = _xml_find_text(root, "./t:Settings/t:StartWhenAvailable").lower()
        if catch_up_str in {"true", "false"}:
            status.catch_up_missed = catch_up_str == "true"

        status.command = _xml_find_text(root, "./t:Actions/t:Exec/t:Command")
        status.arguments = _xml_find_text(root, "./t:Actions/t:Exec/t:Arguments")
        status.all_accounts = _ALL_ACCOUNTS_FLAG in status.arguments.lower()
        jitter_match = _JITTER_RE.search(status.arguments)
        if jitter_match:
            status.jitter_sec = int(jitter_match.group(1))
    except ET.ParseError:
        pass

    csv_proc = _run_schtasks(["/Query", "/TN", task_name, "/FO", "CSV", "/V"])
    if csv_proc.returncode == 0:
        row = _parse_task_csv(csv_proc.stdout)
        status.next_run = _pick_csv_field(row, "Next Run Time", "下次运行时间")
        status.last_run = _pick_csv_field(row, "Last Run Time", "上次运行时间")
        status.last_result = _pick_csv_field(row, "Last Result", "上次结果")
        raw_status = _pick_csv_field(row, "Status", "状态")
        if raw_status:
            status.status_text = raw_status

    if not status.enabled and status.status_text == "已开启":
        status.status_text = "已禁用"
    return status


def install_daily_task(
    daily_time: str = "09:30",
    *,
    jitter_sec: int = 300,
    catch_up_missed: bool = True,
    all_accounts: bool = False,
    project_dir: Path | None = None,
    config_path: Path | None = None,
    task_name: str = TASK_NAME,
) -> ScheduleStatus:
    """Create or replace the Windows daily scheduled task without requiring admin rights."""
    validate_daily_time(daily_time)
    proj = (project_dir or default_project_dir()).resolve()
    pythonw = resolve_silent_python()
    xml_content = build_task_xml(
        daily_time=daily_time,
        project_dir=proj,
        pythonw_path=pythonw,
        jitter_sec=jitter_sec,
        config_path=config_path,
        catch_up_missed=catch_up_missed,
        all_accounts=all_accounts,
    )

    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="ncmp_task_", suffix=".xml")
        os.close(fd)
        Path(tmp_path).write_bytes(xml_content.encode("utf-16"))
        proc = _run_schtasks(["/Create", "/TN", task_name, "/XML", tmp_path, "/F"])
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise SchedulerError(f"创建 Windows 定时任务失败：{detail or f'exit={proc.returncode}'}")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return query_daily_task(task_name)


def remove_daily_task(task_name: str = TASK_NAME) -> bool:
    """Delete the Windows scheduled task if present. Returns True if removed."""
    existing = query_daily_task(task_name)
    if not existing.installed:
        return False
    proc = _run_schtasks(["/Delete", "/TN", task_name, "/F"])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise SchedulerError(f"删除 Windows 定时任务失败：{detail or f'exit={proc.returncode}'}")
    return True


def build_autostart_command(
    mode: str = "gui",
    *,
    delay_sec: int = 25,
    auto_close: bool = True,
    all_accounts: bool = False,
    project_dir: Path | None = None,
    pythonw_path: Path | None = None,
    config_path: Path | None = None,
    frozen: bool | None = None,
) -> str:
    """Build the HKCU Run command line for logon autostart (`gui` or `silent` mode)."""
    if mode not in {"gui", "silent"}:
        raise ValueError(f"不支持的自启动模式：{mode!r}（仅支持 'gui' 或 'silent'）")
    proj = (project_dir or default_project_dir()).resolve()
    pyw = (pythonw_path or resolve_silent_python()).resolve()
    use_frozen = is_frozen_bundle() if frozen is None else bool(frozen)
    safe_delay = max(0, int(delay_sec))

    if use_frozen:
        if mode == "gui":
            parts = [f'"{pyw}"', "--auto-run", "--startup-delay", str(safe_delay)]
            if auto_close:
                parts.append("--auto-close")
        else:
            parts = [f'"{pyw}"', "run", "--jitter", str(safe_delay)]
    elif mode == "gui":
        launcher = (proj / "gui.pyw").resolve()
        parts = [f'"{pyw}"', f'"{launcher}"', "--auto-run", "--startup-delay", str(safe_delay)]
        if auto_close:
            parts.append("--auto-close")
    else:
        script = (proj / "main.py").resolve()
        parts = [f'"{pyw}"', f'"{script}"', "run", "--jitter", str(safe_delay)]

    if all_accounts:
        parts.append(_ALL_ACCOUNTS_FLAG)
    if config_path is not None:
        parts.extend(["--config", f'"{config_path.resolve()}"'])
    return " ".join(parts)


def parse_autostart_command(command: str) -> AutostartStatus:
    """Parse an existing HKCU Run command line into an AutostartStatus."""
    raw = (command or "").strip()
    if not raw:
        return AutostartStatus(enabled=False)

    lower = raw.lower()
    all_acc = _ALL_ACCOUNTS_FLAG in lower
    if "gui.pyw" in lower or "--auto-run" in lower or "--startup-delay" in lower:
        delay_match = _STARTUP_DELAY_RE.search(raw)
        delay_sec = int(delay_match.group(1)) if delay_match else 0
        auto_close = "--auto-close" in lower
        return AutostartStatus(
            enabled=True,
            mode="gui",
            delay_sec=delay_sec,
            auto_close=auto_close,
            all_accounts=all_acc,
            command=raw,
        )
    if "main.py" in lower or re.search(r"(?:^|\s)run(?:\s|$)", lower):
        jitter_match = _JITTER_RE.search(raw)
        delay_sec = int(jitter_match.group(1)) if jitter_match else 0
        return AutostartStatus(
            enabled=True,
            mode="silent",
            delay_sec=delay_sec,
            auto_close=True,
            all_accounts=all_acc,
            command=raw,
        )
    return AutostartStatus(enabled=True, mode="gui", delay_sec=0, auto_close=False, all_accounts=all_acc, command=raw)


def _open_run_key(access: int):
    if sys.platform != "win32":
        raise SchedulerError("当前仅支持在 Windows 系统上管理开机自启动。")
    import winreg

    return winreg, winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, access)


def query_autostart(value_name: str = AUTOSTART_VALUE_NAME) -> AutostartStatus:
    """Read current HKCU logon autostart entry without requiring admin rights."""
    if sys.platform != "win32":
        return AutostartStatus(enabled=False)
    try:
        winreg, key = _open_run_key(__import__("winreg").KEY_READ)
    except OSError as exc:
        raise SchedulerError(f"读取开机自启动注册表失败：{exc}") from exc

    try:
        value, _reg_type = winreg.QueryValueEx(key, value_name)
    except FileNotFoundError:
        return AutostartStatus(enabled=False)
    except OSError as exc:
        raise SchedulerError(f"读取开机自启动项失败：{exc}") from exc
    finally:
        winreg.CloseKey(key)

    return parse_autostart_command(str(value or ""))


def enable_autostart(
    mode: str = "gui",
    *,
    delay_sec: int = 25,
    auto_close: bool = True,
    all_accounts: bool = False,
    project_dir: Path | None = None,
    config_path: Path | None = None,
    value_name: str = AUTOSTART_VALUE_NAME,
) -> AutostartStatus:
    """Register or update the HKCU logon autostart entry (no admin/UAC required)."""
    cmd = build_autostart_command(
        mode=mode,
        delay_sec=delay_sec,
        auto_close=auto_close,
        all_accounts=all_accounts,
        project_dir=project_dir,
        config_path=config_path,
    )
    try:
        winreg, key = _open_run_key(__import__("winreg").KEY_SET_VALUE)
    except OSError as exc:
        raise SchedulerError(f"写入开机自启动注册表失败：{exc}") from exc

    try:
        winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
    except OSError as exc:
        raise SchedulerError(f"保存开机自启动项失败：{exc}") from exc
    finally:
        winreg.CloseKey(key)

    return parse_autostart_command(cmd)


def disable_autostart(value_name: str = AUTOSTART_VALUE_NAME) -> bool:
    """Remove the HKCU logon autostart entry if present. Returns True if removed."""
    try:
        winreg, key = _open_run_key(__import__("winreg").KEY_SET_VALUE)
    except OSError as exc:
        raise SchedulerError(f"打开开机自启动注册表失败：{exc}") from exc

    try:
        winreg.DeleteValue(key, value_name)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SchedulerError(f"删除开机自启动项失败：{exc}") from exc
    finally:
        winreg.CloseKey(key)
