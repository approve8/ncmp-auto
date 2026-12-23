from __future__ import annotations

import logging
import queue
import random
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.api import AccountInfo, DailyTaskInfo, EvaluateReceipt, NeteasePartnerClient, PartnerWork, RiskControlError
from ncmp_auto.config import AppConfig, AuthConfig, StrategyConfig, load_config, save_app_config
from ncmp_auto.gui import CookieLoginDialog, NcmpGuiApp, QueueLogHandler
from ncmp_auto.runner import EXIT_OK, EXIT_RISK_CONTROL, RunSummary, TaskRunner
from ncmp_auto.storage import EvaluationRecord, ProgressStore, get_week_id
from ncmp_auto.strategy import RatingStrategy


class TestConfigSaveAll(unittest.TestCase):
    def test_save_app_config_roundtrip_preserves_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            cfg_path.write_text(
                yaml.safe_dump({"custom_section": {"keep": 123}, "strategy": {"extra_unknown": "abc"}}),
                encoding="utf-8",
            )
            cfg = AppConfig(
                auth=AuthConfig(music_u="u123", csrf="c456", auto_refresh=False),
                strategy=StrategyConfig(
                    enable_extra=False,
                    base_daily_limit=3,
                    extra_daily_limit=7,
                    score_min=4,
                    score_max=5,
                    score_weights=[0.4, 0.6],
                    delay_min_sec=10.0,
                    delay_max_sec=18.0,
                    comment="nice",
                    sync_yun_circle=True,
                ),
                config_path=cfg_path,
            )
            save_app_config(cfg)
            self.assertTrue(cfg.loaded_from_file)

            raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["custom_section"]["keep"], 123)
            self.assertEqual(raw["strategy"]["extra_unknown"], "abc")

            reloaded = load_config(cfg_path)
            self.assertEqual(reloaded.auth.music_u, "u123")
            self.assertEqual(reloaded.auth.csrf, "c456")
            self.assertFalse(reloaded.auth.auto_refresh)
            self.assertFalse(reloaded.strategy.enable_extra)
            self.assertEqual(reloaded.strategy.base_daily_limit, 3)
            self.assertEqual(reloaded.strategy.extra_daily_limit, 7)
            self.assertEqual(reloaded.strategy.score_min, 4)
            self.assertEqual(reloaded.strategy.score_max, 5)
            self.assertEqual(reloaded.strategy.score_weights, [0.4, 0.6])
            self.assertEqual(reloaded.strategy.comment, "nice")
            self.assertTrue(reloaded.strategy.sync_yun_circle)


class TestRunnerCancellation(unittest.TestCase):
    def test_cancels_before_first_submission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                auth=AuthConfig(music_u="u", csrf="c", auto_refresh=False),
                strategy=StrategyConfig(enable_extra=True, delay_min_sec=0.0, delay_max_sec=0.0),
            )
            cfg.storage.data_dir = tmp
            client = mock.Mock()
            client.music_u = "u"
            client.csrf = "c"
            client.get_account_info.return_value = AccountInfo(user_id="1", nickname="Tester")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[PartnerWork(task_id="t1", work_id="w1", song_name="S1")],
            )
            stop_event = threading.Event()
            stop_event.set()

            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                stop_event=stop_event,
            )
            summary = runner.run()
            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertTrue(summary.cancelled)
            self.assertEqual(client.evaluate_work.call_count, 0)

    def test_cancels_promptly_during_delay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig(
                auth=AuthConfig(music_u="u", csrf="c", auto_refresh=False),
                strategy=StrategyConfig(
                    enable_extra=False,
                    delay_min_sec=30.0,
                    delay_max_sec=30.0,
                    first_delay_enabled=False,
                    long_pause_prob=0.0,
                ),
            )
            cfg.storage.data_dir = tmp
            stop_event = threading.Event()

            client = mock.Mock()
            client.music_u = "u"
            client.csrf = "c"
            client.get_account_info.return_value = AccountInfo(user_id="1", nickname="Tester")
            client.get_daily_task.return_value = DailyTaskInfo(
                task_id="t1",
                completed=False,
                works=[
                    PartnerWork(task_id="t1", work_id="w1", song_name="S1"),
                    PartnerWork(task_id="t1", work_id="w2", song_name="S2"),
                ],
            )

            def _eval_and_trigger_stop(**_kwargs: object) -> EvaluateReceipt:
                timer = threading.Timer(0.1, stop_event.set)
                timer.start()
                return EvaluateReceipt(code=200, message="ok", success=True)

            client.evaluate_work.side_effect = _eval_and_trigger_stop

            start = time.monotonic()
            runner = TaskRunner(
                config=cfg,
                client=client,
                strategy=RatingStrategy(cfg.strategy, rng=random.Random(0)),
                store=ProgressStore(tmp),
                stop_event=stop_event,
            )
            summary = runner.run()
            elapsed = time.monotonic() - start

            self.assertEqual(summary.exit_code, EXIT_OK)
            self.assertTrue(summary.cancelled)
            self.assertEqual(summary.base_submitted, 1)
            self.assertEqual(client.evaluate_work.call_count, 1)
            self.assertLess(elapsed, 2.0)


class TestQueueLogHandler(unittest.TestCase):
    def test_handler_pushes_formatted_records(self) -> None:
        q: queue.Queue[tuple[str, str]] = queue.Queue()
        handler = QueueLogHandler(q)
        test_logger = logging.getLogger("ncmp_auto.test_queue_handler")
        test_logger.setLevel(logging.INFO)
        test_logger.propagate = False
        test_logger.addHandler(handler)
        try:
            test_logger.info("hello %s", "gui")
        finally:
            test_logger.removeHandler(handler)

        level, text = q.get_nowait()
        self.assertEqual(level, "INFO")
        self.assertIn("[INFO] hello gui", text)


class TestGuiSmoke(unittest.TestCase):
    def test_gui_builds_loads_saves_and_populates_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"

            cfg = AppConfig(
                auth=AuthConfig(music_u="secret_music_u", csrf="secret_csrf", auto_refresh=True),
                strategy=StrategyConfig(
                    enable_extra=True,
                    base_daily_limit=4,
                    extra_daily_limit=6,
                    score_min=3,
                    score_max=5,
                    score_weights=[0.2, 0.5, 0.3],
                    delay_min_sec=12.0,
                    delay_max_sec=20.0,
                ),
                config_path=cfg_path,
            )
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            store = ProgressStore(data_dir)
            week_id = get_week_id()
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 10:00:00",
                    date_cst="2026-12-22",
                    week_id=week_id,
                    user_id="1001",
                    nickname="Tester",
                    task_id="t1",
                    work_id="w1",
                    song_name="GUI Test Song",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )

            root = tk.Tk()
            root.withdraw()
            try:
                app = NcmpGuiApp(root, config_path=cfg_path)
                self.assertEqual(len(app.notebook.tabs()), 5)
                self.assertEqual(app.var_music_u.get(), "secret_music_u")
                self.assertEqual(app.var_base_limit.get(), 4)
                self.assertEqual(app.var_extra_limit.get(), 6)
                self.assertEqual(len(app.history_tree.get_children()), 1)
                self.assertIn("interval", app.history_tree["columns"])
                row_vals = app.history_tree.item(app.history_tree.get_children()[0], "values")
                self.assertEqual(len(row_vals), 8)
                self.assertEqual(row_vals[4], "-")
                self.assertEqual(app.var_sched_hour.get(), 9)
                self.assertEqual(app.var_sched_minute.get(), 30)

                # Modify and save via form collector + persistence
                app.var_comment.set("good track")
                app.var_extra_limit.set(8)
                with mock.patch("ncmp_auto.gui.messagebox.showinfo"):
                    saved = app._save_settings_action()
                self.assertTrue(saved)

                reloaded = load_config(cfg_path)
                self.assertEqual(reloaded.strategy.comment, "good track")
                self.assertEqual(reloaded.strategy.extra_daily_limit, 8)
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_settings_tab_is_scrollable_with_mousewheel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            root = tk.Tk()
            root.geometry("900x420")
            root.update_idletasks()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                app.notebook.select(app.tab_settings)
                root.update()

                scrollregion = app.settings_canvas.cget("scrollregion")
                self.assertTrue(scrollregion)
                y0_before, y1_before = app.settings_canvas.yview()
                self.assertEqual(y0_before, 0.0)
                self.assertLess(y1_before, 1.0)

                # Scrolling down inside settings_inner moves the canvas viewport.
                fake_event = mock.Mock(widget=app.settings_inner, delta=-120, num=0)
                result = app._on_settings_mousewheel(fake_event)
                self.assertEqual(result, "break")
                y0_after, _ = app.settings_canvas.yview()
                self.assertGreater(y0_after, y0_before)

                # Scrolling back up moves viewport back toward top.
                fake_up = mock.Mock(widget=app.settings_inner, delta=120, num=0)
                app._on_settings_mousewheel(fake_up)
                y0_back, _ = app.settings_canvas.yview()
                self.assertLess(y0_back, y0_after)

                # Scrolling while another tab is active is ignored.
                app.notebook.select(app.tab_dashboard)
                root.update_idletasks()
                self.assertIsNone(app._on_settings_mousewheel(fake_event))
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_gui_auto_close_countdown_and_error_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path, auto_close=True)
            try:
                self.assertTrue(app.quick_auto_close.get())

                # Error/risk-control result must NEVER trigger auto-close
                with mock.patch("ncmp_auto.gui.messagebox.showerror"):
                    app._on_run_finished(RunSummary(exit_code=EXIT_RISK_CONTROL, message="8821"))
                self.assertIsNone(app._autoclose_after_id)

                # Successful completion schedules auto-close countdown
                app._on_run_finished(RunSummary(exit_code=EXIT_OK, base_completed=True))
                self.assertIsNotNone(app._autoclose_after_id)

                # Unchecking checkbox aborts auto-close cleanly
                app.quick_auto_close.set(False)
                app._tick_auto_close(3)
                self.assertIsNone(app._autoclose_after_id)
                self.assertFalse(app._destroyed)
            finally:
                if not app._destroyed:
                    app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)


class TestQrProtocolAndRiskControl(unittest.TestCase):
    def test_cookie_login_dialog_builds_cleanly(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            dlg = CookieLoginDialog(root, AppConfig(), on_success=lambda *_: None)
            try:
                self.assertIn("Cookie", dlg.title())
                self.assertTrue(dlg.browser_var.get())
            finally:
                dlg._close()
        finally:
            root.destroy()

    def test_qr_endpoints_use_type_3_and_handle_minus_462(self) -> None:
        client = NeteasePartnerClient(api_config=AppConfig().api)
        with mock.patch.object(client, "_weapi_post", return_value=({"code": 200, "unikey": "uk-123"}, mock.Mock())) as post_mock:
            unikey = client.create_qr_key()
            self.assertEqual(unikey, "uk-123")
            self.assertEqual(post_mock.call_args.args[1], {"type": 3})

        with mock.patch.object(client, "_weapi_post", return_value=({"code": 801, "message": "waiting"}, mock.Mock())) as post_mock:
            status = client.poll_qr_status("uk-123")
            self.assertEqual(status.code, 801)
            self.assertEqual(post_mock.call_args.args[1], {"key": "uk-123", "type": 3, "noCheckToken": True})

        fake_resp = mock.Mock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"code": -462, "message": "need verify"}
        with mock.patch.object(client.session, "post", return_value=fake_resp):
            with self.assertRaises(RiskControlError):
                client.poll_qr_status("uk-123")


class TestGuiLaunchers(unittest.TestCase):
    def test_direct_gui_py_and_pyw_help(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        for rel in ("src/ncmp_auto/gui.py", "gui.pyw"):
            proc = subprocess.run(
                [sys.executable, str(repo_root / rel), "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{rel} failed:\n{proc.stderr}\n{proc.stdout}")
            self.assertIn("ncmp-auto-gui", proc.stdout)


if __name__ == "__main__":
    unittest.main()
