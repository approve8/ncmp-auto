from __future__ import annotations

import logging
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.config import LoggingConfig
from ncmp_auto.logger import setup_logging
from ncmp_auto.scheduler import (
    _TASK_NS,
    TASK_NAME,
    build_autostart_command,
    build_task_xml,
    disable_autostart,
    enable_autostart,
    install_daily_task,
    parse_autostart_command,
    query_autostart,
    query_daily_task,
    remove_daily_task,
    validate_daily_time,
)


class TestScheduler(unittest.TestCase):
    def test_validate_daily_time(self) -> None:
        self.assertEqual(validate_daily_time("09:30"), (9, 30))
        self.assertEqual(validate_daily_time("0:5"), (0, 5))
        self.assertEqual(validate_daily_time("23:59"), (23, 59))
        for bad in ("", "24:00", "12:60", "9", "ab:cd", "12:30:00"):
            with self.assertRaises(ValueError):
                validate_daily_time(bad)

    def test_build_task_xml_structure(self) -> None:
        proj = Path(r"C:\Users\Demo\ncmp-auto")
        pyw = Path(r"C:\Python312\pythonw.exe")
        xml_str = build_task_xml(
            "08:45",
            proj,
            pyw,
            jitter_sec=420,
            catch_up_missed=True,
        )
        # Strip explicit UTF-16 declaration so ET.fromstring parses str
        parseable = xml_str.replace('encoding="UTF-16"', 'encoding="UTF-8"')
        root = ET.fromstring(parseable)
        ns = {"t": _TASK_NS}

        self.assertTrue(root.find(".//t:CalendarTrigger/t:StartBoundary", ns).text.endswith("T08:45:00"))
        self.assertEqual(root.find("./t:Principals/t:Principal/t:RunLevel", ns).text, "LeastPrivilege")
        self.assertEqual(root.find("./t:Settings/t:StartWhenAvailable", ns).text, "true")
        self.assertEqual(root.find("./t:Settings/t:RunOnlyIfNetworkAvailable", ns).text, "true")
        self.assertEqual(root.find("./t:Settings/t:DisallowStartIfOnBatteries", ns).text, "false")
        self.assertEqual(root.find("./t:Actions/t:Exec/t:Command", ns).text, str(pyw.resolve()))
        args_text = root.find("./t:Actions/t:Exec/t:Arguments", ns).text
        self.assertIn("--jitter 420", args_text)
        self.assertIn("run", args_text)

    def test_query_daily_task_parses_xml_and_chinese_csv(self) -> None:
        xml_text = build_task_xml(
            "10:15",
            Path(r"C:\demo"),
            Path(r"C:\Python312\pythonw.exe"),
            jitter_sec=180,
            catch_up_missed=False,
        )
        csv_text = (
            '"任务名","下次运行时间","状态","上次运行时间","上次结果"\r\n'
            f'"\\{TASK_NAME}","2026/12/23 10:15:00","就绪","2026/12/22 10:15:00","0"\r\n'
        )
        with mock.patch("ncmp_auto.scheduler.sys.platform", "win32"):
            with mock.patch(
                "ncmp_auto.scheduler._run_schtasks",
                side_effect=[
                    subprocess.CompletedProcess([], 0, xml_text, ""),
                    subprocess.CompletedProcess([], 0, csv_text, ""),
                ],
            ):
                st = query_daily_task(TASK_NAME)
        self.assertTrue(st.installed)
        self.assertTrue(st.enabled)
        self.assertEqual(st.daily_time, "10:15")
        self.assertEqual(st.jitter_sec, 180)
        self.assertFalse(st.catch_up_missed)
        self.assertEqual(st.next_run, "2026/12/23 10:15:00")
        self.assertEqual(st.last_run, "2026/12/22 10:15:00")
        self.assertEqual(st.last_result, "0")
        self.assertEqual(st.status_text, "就绪")

    def test_query_daily_task_missing(self) -> None:
        with mock.patch("ncmp_auto.scheduler.sys.platform", "win32"):
            with mock.patch(
                "ncmp_auto.scheduler._run_schtasks",
                return_value=subprocess.CompletedProcess([], 1, "", "ERROR: not found"),
            ):
                st = query_daily_task(TASK_NAME)
        self.assertFalse(st.installed)
        self.assertEqual(st.status_text, "未开启")

    def test_install_and_remove_task_mocked(self) -> None:
        captured_bytes: dict[str, bytes] = {}

        def _fake_run(args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[0] == "/Create":
                xml_path = Path(args[args.index("/XML") + 1])
                captured_bytes["data"] = xml_path.read_bytes()
                return subprocess.CompletedProcess(args, 0, "SUCCESS", "")
            if args[0] == "/Query" and "/XML" in args:
                xml_str = captured_bytes["data"].decode("utf-16")
                return subprocess.CompletedProcess(args, 0, xml_str, "")
            if args[0] == "/Query":
                csv_text = '"TaskName","Next Run Time","Status","Last Run Time","Last Result"\r\n"\\NcmpAutoScore","2026/12/23 09:30:00","Ready","N/A","0"\r\n'
                return subprocess.CompletedProcess(args, 0, csv_text, "")
            if args[0] == "/Delete":
                return subprocess.CompletedProcess(args, 0, "SUCCESS", "")
            return subprocess.CompletedProcess(args, 1, "", "unexpected")

        with mock.patch("ncmp_auto.scheduler.sys.platform", "win32"):
            with mock.patch("ncmp_auto.scheduler._run_schtasks", side_effect=_fake_run):
                st = install_daily_task("09:30", jitter_sec=300, catch_up_missed=True)
                self.assertTrue(st.installed)
                self.assertEqual(st.daily_time, "09:30")
                # UTF-16 BOM present
                self.assertTrue(captured_bytes["data"].startswith(b"\xff\xfe"))
                self.assertTrue(remove_daily_task())

    def test_pythonw_logging_with_none_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_cfg = LoggingConfig(log_dir=tmp, log_file="silent.log")
            with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
                test_logger = setup_logging(log_cfg)
                try:
                    test_logger.info("background silent run ok")
                finally:
                    for handler in list(test_logger.handlers):
                        handler.close()
                        test_logger.removeHandler(handler)
            content = (Path(tmp) / "silent.log").read_text(encoding="utf-8")
            self.assertIn("background silent run ok", content)


class TestAutostart(unittest.TestCase):
    def test_build_and_parse_autostart_commands(self) -> None:
        proj = Path(r"C:\Users\Demo\ncmp-auto")
        pyw = Path(r"C:\Python312\pythonw.exe")

        gui_cmd = build_autostart_command(
            mode="gui", delay_sec=25, auto_close=True, project_dir=proj, pythonw_path=pyw
        )
        self.assertIn("gui.pyw", gui_cmd)
        self.assertIn("--auto-run", gui_cmd)
        self.assertIn("--startup-delay 25", gui_cmd)
        self.assertIn("--auto-close", gui_cmd)
        st_gui = parse_autostart_command(gui_cmd)
        self.assertTrue(st_gui.enabled)
        self.assertEqual(st_gui.mode, "gui")
        self.assertEqual(st_gui.delay_sec, 25)
        self.assertTrue(st_gui.auto_close)

        gui_keep = build_autostart_command(
            mode="gui", delay_sec=10, auto_close=False, project_dir=proj, pythonw_path=pyw
        )
        st_keep = parse_autostart_command(gui_keep)
        self.assertEqual(st_keep.mode, "gui")
        self.assertEqual(st_keep.delay_sec, 10)
        self.assertFalse(st_keep.auto_close)

        silent_cmd = build_autostart_command(
            mode="silent", delay_sec=120, auto_close=True, project_dir=proj, pythonw_path=pyw
        )
        st_silent = parse_autostart_command(silent_cmd)
        self.assertEqual(st_silent.mode, "silent")
        self.assertEqual(st_silent.delay_sec, 120)
        self.assertTrue(st_silent.auto_close)

        with self.assertRaises(ValueError):
            build_autostart_command(mode="invalid")

    def test_winreg_query_enable_disable_mocked(self) -> None:
        store: dict[str, str] = {}

        class _FakeKey:
            pass

        fake_winreg = mock.Mock()
        fake_winreg.HKEY_CURRENT_USER = 1
        fake_winreg.KEY_READ = 2
        fake_winreg.KEY_SET_VALUE = 4
        fake_winreg.REG_SZ = 1
        fake_winreg.OpenKey.return_value = _FakeKey()

        def _query_val(_key: object, name: str) -> tuple[str, int]:
            if name not in store:
                raise FileNotFoundError(name)
            return store[name], 1

        def _set_val(_key: object, name: str, _res: int, _t: int, val: str) -> None:
            store[name] = val

        def _del_val(_key: object, name: str) -> None:
            if name not in store:
                raise FileNotFoundError(name)
            del store[name]

        fake_winreg.QueryValueEx.side_effect = _query_val
        fake_winreg.SetValueEx.side_effect = _set_val
        fake_winreg.DeleteValue.side_effect = _del_val

        with mock.patch("ncmp_auto.scheduler.sys.platform", "win32"):
            with mock.patch.dict(sys.modules, {"winreg": fake_winreg}):
                self.assertFalse(query_autostart("TestVal").enabled)
                st = enable_autostart(mode="gui", delay_sec=30, auto_close=True, value_name="TestVal")
                self.assertTrue(st.enabled)
                self.assertEqual(st.delay_sec, 30)
                self.assertTrue(query_autostart("TestVal").enabled)
                self.assertTrue(disable_autostart("TestVal"))
                self.assertFalse(disable_autostart("TestVal"))
                self.assertFalse(query_autostart("TestVal").enabled)

    def test_all_accounts_flag_roundtrip(self) -> None:
        from ncmp_auto.scheduler import build_autostart_command, build_task_xml, parse_autostart_command

        cmd = build_autostart_command(
            mode="gui",
            delay_sec=20,
            auto_close=True,
            all_accounts=True,
            project_dir=Path("C:/tmp/proj"),
            pythonw_path=Path("C:/tmp/pythonw.exe"),
        )
        parsed = parse_autostart_command(cmd)
        self.assertTrue(parsed.all_accounts)
        xml_text = build_task_xml(
            "09:30",
            project_dir=Path("C:/tmp/proj"),
            pythonw_path=Path("C:/tmp/pythonw.exe"),
            all_accounts=True,
        )
        self.assertIn("--all-accounts", xml_text)

    def test_frozen_schedule_autostart_and_path_normalization(self) -> None:
        import importlib.util
        from ncmp_auto.gui import main as gui_main

        exe = Path("C:/portable/ncmp-auto.exe")
        xml_frozen = build_task_xml(
            "08:30",
            project_dir=Path("C:/portable"),
            pythonw_path=exe,
            jitter_sec=120,
            all_accounts=True,
            frozen=True,
        )
        parseable = xml_frozen.replace('encoding="UTF-16"', 'encoding="UTF-8"')
        root = ET.fromstring(parseable)
        ns = {"t": _TASK_NS}
        args_text = root.find("./t:Actions/t:Exec/t:Arguments", ns).text
        self.assertNotIn("main.py", args_text)
        self.assertTrue(args_text.startswith("run --jitter 120"))
        self.assertIn("--all-accounts", args_text)

        gui_cmd = build_autostart_command(
            mode="gui",
            delay_sec=15,
            auto_close=True,
            all_accounts=True,
            project_dir=Path("C:/portable"),
            pythonw_path=exe,
            frozen=True,
        )
        self.assertNotIn("gui.pyw", gui_cmd)
        st_gui = parse_autostart_command(gui_cmd)
        self.assertEqual(st_gui.mode, "gui")
        self.assertEqual(st_gui.delay_sec, 15)
        self.assertTrue(st_gui.auto_close)
        self.assertTrue(st_gui.all_accounts)

        silent_cmd = build_autostart_command(
            mode="silent",
            delay_sec=90,
            all_accounts=True,
            project_dir=Path("C:/portable"),
            pythonw_path=exe,
            frozen=True,
        )
        self.assertNotIn("main.py", silent_cmd)
        st_silent = parse_autostart_command(silent_cmd)
        self.assertEqual(st_silent.mode, "silent")
        self.assertEqual(st_silent.delay_sec, 90)
        self.assertTrue(st_silent.auto_close)
        self.assertTrue(st_silent.all_accounts)

        # Verify main._normalize_cli_paths converts relative paths against original CWD
        root_main = Path(__file__).resolve().parents[1] / "main.py"
        spec = importlib.util.spec_from_file_location("ncmp_root_main_test", root_main)
        assert spec is not None and spec.loader is not None
        main_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main_mod)
        orig = Path("C:/some/external/dir")
        normed = main_mod._normalize_cli_paths(["run", "--config", "a/b.yaml", "--export-csv=out/r.csv"], orig)
        self.assertEqual(normed[2], str((orig / "a/b.yaml").resolve()))
        self.assertEqual(normed[3], f"--export-csv={str((orig / 'out/r.csv').resolve())}")

        # Verify gui.main dispatches CLI subcommands (for frozen executable scheduled runs)
        with self.assertRaises(SystemExit) as ctx:
            gui_main(["status", "--help"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
