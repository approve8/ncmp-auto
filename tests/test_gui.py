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

from ncmp_auto.api import AccountInfo, AuthExpiredError, DailyTaskInfo, EvaluateReceipt, NeteasePartnerClient, PartnerWork, RiskControlError
from ncmp_auto.config import AppConfig, AuthConfig, StrategyConfig, load_config, save_app_config, upsert_cookie_account
from ncmp_auto.cookie_extractor import CookieExtractBrowserClosed, CookieExtractLaunchError
from ncmp_auto.gui import CookieLoginDialog, CookieManagerDialog, NcmpGuiApp, QueueLogHandler
from ncmp_auto.runner import EXIT_OK, EXIT_RISK_CONTROL, RunSummary, TaskRunner
from ncmp_auto.storage import EvaluationRecord, ProgressStore, get_week_id, now_cst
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
                self.assertEqual(len(app.notebook.tabs()), 8)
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

    def test_cookie_login_dialog_shows_explicit_error_popups(self) -> None:
        def _flush(win: tk.Tk, dlg: CookieLoginDialog) -> None:
            for _ in range(30):
                dlg._drain_ui_queue()
                win.update()
                time.sleep(0.01)

        root = tk.Tk()
        root.withdraw()
        try:
            on_ok = mock.Mock()
            dlg = CookieLoginDialog(root, AppConfig(), on_success=on_ok)
            try:
                # 1. Launch error shows showerror popup
                with mock.patch("ncmp_auto.gui.extract_cookie_via_browser", side_effect=CookieExtractLaunchError("edge exit")):
                    with mock.patch("ncmp_auto.gui.messagebox.showerror") as err_mock:
                        dlg._start_browser_extract()
                        _flush(root, dlg)
                        self.assertEqual(err_mock.call_count, 1)

                # 2. Browser closed unexpectedly (without clicking cancel) shows showwarning popup
                with mock.patch("ncmp_auto.gui.extract_cookie_via_browser", side_effect=CookieExtractBrowserClosed("browser closed")):
                    with mock.patch("ncmp_auto.gui.messagebox.showwarning") as warn_mock:
                        dlg._start_browser_extract()
                        _flush(root, dlg)
                        self.assertEqual(warn_mock.call_count, 1)

                # 3. Invalid cookie on verification shows showerror and does NOT call on_success
                with mock.patch.object(NeteasePartnerClient, "get_account_info", side_effect=AuthExpiredError("301 expired", code=301)):
                    with mock.patch("ncmp_auto.gui.messagebox.showerror") as err_mock:
                        dlg._verify_and_save("bad_u", "bad_c")
                        _flush(root, dlg)
                        self.assertEqual(err_mock.call_count, 1)
                        self.assertEqual(on_ok.call_count, 0)
            finally:
                dlg._close()
        finally:
            root.destroy()

    def test_calendar_tab_renders_28_days_toggles_and_outputs_3d_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            today = now_cst().strftime("%Y-%m-%d")
            week_id = get_week_id()
            store = ProgressStore(data_dir)
            store.append_record(
                EvaluationRecord(
                    timestamp_cst=f"{today} 10:15:00",
                    date_cst=today,
                    week_id=week_id,
                    user_id="1001",
                    nickname="Tester",
                    task_id="t1",
                    work_id="w3d",
                    song_name="Three Dim Song",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                    dimension_scores={"词曲": 4, "编曲": 5, "演唱": 4},
                )
            )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                self.assertEqual(len(app._cal_cells), 28)

                # Today's 3D song appears in both history_tree and calendar detail text
                row_vals = app.history_tree.item(app.history_tree.get_children()[0], "values")
                self.assertEqual(row_vals[3], "4 (词4/编5/演4)")
                app._on_calendar_day_clicked(today, toggle=False)
                detail_text = app.cal_day_text.get("1.0", "end")
                self.assertIn("Three Dim Song", detail_text)
                self.assertIn("词曲: 4分", detail_text)
                self.assertIn("编曲: 5分", detail_text)
                self.assertIn("演唱: 4分", detail_text)

                # Click a future date to toggle manual_skip <-> manual_rate
                window = store.get_period_window(offset=1)
                future_day = window.weeks[0][0]
                app._shift_calendar_period(1)
                app._on_calendar_day_clicked(future_day, toggle=True)
                self.assertEqual(store.get_day_plan(future_day), "manual_skip")
                app._on_calendar_day_clicked(future_day, toggle=True)
                self.assertEqual(store.get_day_plan(future_day), "manual_rate")

                # Generate random period plan requires confirmation and respects weekly cap
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=True):
                    app._generate_random_period_plan_action()
                plan = store.get_calendar_plan()
                for wk in window.weeks:
                    self.assertLessEqual(sum(1 for d in wk if plan.get(d) == "auto_skip"), 2)
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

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

    def test_cookie_manager_and_header_switcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            upsert_cookie_account(
                cfg,
                music_u="secret_token_alpha_9999",
                csrf="csrf_a",
                name="主号",
                user_id="1001",
                nickname="Alpha",
            )
            upsert_cookie_account(
                cfg,
                music_u="secret_token_beta_8888",
                csrf="csrf_b",
                name="小号",
                user_id="1002",
                nickname="Beta",
                set_active=False,
            )
            save_app_config(cfg)

            store = ProgressStore(data_dir)
            today = now_cst().strftime("%Y-%m-%d")
            week_id = get_week_id()
            store.append_record(
                EvaluationRecord(
                    timestamp_cst=f"{today} 09:00:00",
                    date_cst=today,
                    week_id=week_id,
                    user_id="1001",
                    nickname="Alpha",
                    task_id="t1",
                    work_id="w1",
                    song_name="Alpha Song",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                self.assertEqual(list(app.header_account_combo["values"]), ["主号", "小号"])
                self.assertEqual(app.header_account_var.get(), "主号")
                self.assertEqual(app.card_local_var.get(), "1 / 0")

                # Switch via header dropdown
                app.header_account_var.set("小号")
                app._on_header_account_selected()
                self.assertEqual(app.var_music_u.get(), "secret_token_beta_8888")
                self.assertEqual(app.card_local_var.get(), "0 / 0")
                reloaded = load_config(cfg_path)
                self.assertEqual(reloaded.auth.music_u, "secret_token_beta_8888")

                # Open CookieManagerDialog and verify masked tokens + batch check + delete
                dlg = CookieManagerDialog(root, app.cfg, on_accounts_changed=lambda *_: None)
                try:
                    rows = [dlg.tree.item(iid, "values") for iid in dlg.tree.get_children()]
                    self.assertEqual(len(rows), 2)
                    # Raw token must never appear in table
                    self.assertNotIn("secret_token_alpha_9999", str(rows))
                    self.assertIn("secr...9999", str(rows))

                    def _fake_get_info(self_client: NeteasePartnerClient) -> AccountInfo:
                        if self_client.music_u == "secret_token_beta_8888":
                            return AccountInfo(user_id="1002", nickname="Beta")
                        raise AuthExpiredError("expired", code=301)

                    with mock.patch.object(NeteasePartnerClient, "get_account_info", _fake_get_info):
                        dlg._check_all_async()
                        for _ in range(30):
                            dlg._drain_ui_queue()
                            root.update()
                            time.sleep(0.01)

                    statuses = {iid: dlg.tree.item(iid, "values")[5] for iid in dlg.tree.get_children()}
                    self.assertEqual(statuses["1001"], "已失效 ✗")
                    self.assertEqual(statuses["1002"], "有效 ✓")

                    # Delete inactive account
                    dlg.tree.selection_set("1001")
                    with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=True):
                        dlg._delete_selected()
                    self.assertEqual(len(dlg.tree.get_children()), 1)
                    self.assertEqual(len(load_config(cfg_path).accounts), 1)
                finally:
                    dlg._close()
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_stats_search_and_ui_queue_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            store = ProgressStore(data_dir)
            today = now_cst().strftime("%Y-%m-%d")
            week_id = get_week_id()
            for idx, name in enumerate(("Morning Jazz", "Night LoFi"), start=1):
                store.append_record(
                    EvaluationRecord(
                        timestamp_cst=f"{today} 09:0{idx}:00",
                        date_cst=today,
                        week_id=week_id,
                        user_id="1001",
                        nickname="Tester",
                        task_id="t1",
                        work_id=f"w{idx}",
                        song_name=name,
                        task_kind="base",
                        score=4,
                        success=True,
                        receipt_code=200,
                        receipt_message="ok",
                    )
                )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                self.assertEqual(len(app.history_tree.get_children()), 2)
                app.stats_search_var.set("LoFi")
                app._refresh_stats_view()
                self.assertEqual(len(app.history_tree.get_children()), 1)

                called: list[str] = []
                app._dispatch(lambda: called.append("ok"))
                app._drain_ui_queue()
                self.assertEqual(called, ["ok"])
                self.assertIsInstance(app.cal_canvas, tk.Canvas)
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_gui_multi_account_calendar_scope_isolation_and_global_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            acc_a = upsert_cookie_account(cfg, music_u="ua", csrf="ca", name="账号A", user_id="1001", nickname="A")
            acc_b = upsert_cookie_account(cfg, music_u="ub", csrf="cb", name="账号B", set_active=False)
            save_app_config(cfg)

            today = now_cst().strftime("%Y-%m-%d")
            store = ProgressStore(data_dir)
            store.append_record(
                EvaluationRecord(
                    timestamp_cst=f"{today} 09:00:00",
                    date_cst=today,
                    week_id=get_week_id(),
                    user_id="1001",
                    nickname="A",
                    task_id="t1",
                    work_id="w1",
                    song_name="Account A Song",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                future_day = app.store.get_period_window(offset=1).weeks[0][0]
                app._shift_calendar_period(1)
                app._on_calendar_day_clicked(future_day, toggle=True)
                # MUST write to account A scope, NOT global calendar_plan
                self.assertEqual(app.store.get_day_plan_detail(future_day, account_scope=acc_a.id), ("manual_skip", "account"))
                self.assertEqual(app.store.get_calendar_plan(), {})

                # Switch to UID-less account B — must NOT see A's history or A's skip plan
                app._switch_active_account(acc_b.id)
                self.assertEqual(app.store.get_day_plan_detail(future_day, account_scope=acc_b.id), (None, "none"))
                self.assertEqual(app.card_local_var.get(), "0 / 0")
                app._on_calendar_day_clicked(today, toggle=False)
                self.assertNotIn("Account A Song", app.cal_day_text.get("1.0", "end"))

                # Switching calendar scope dropdown to global edits global default plan
                app.cal_scope_var.set("全局默认计划")
                app._on_calendar_day_clicked(future_day, toggle=True)
                self.assertEqual(app.store.get_calendar_plan().get(future_day), "manual_skip")
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_gui_forbids_auto_close_on_abnormal_outcomes_and_redacts_logs(self) -> None:
        from ncmp_auto.runner import (
            EXIT_NEEDS_VERIFY,
            OUTCOME_NEEDS_VERIFY,
            OUTCOME_PARTIAL_SUCCESS,
            OUTCOME_PROTECTED_STOP,
        )

        # QueueLogHandler must redact secrets
        q: queue.Queue[tuple[str, str]] = queue.Queue()
        handler = QueueLogHandler(q)
        test_logger = logging.getLogger("ncmp_auto.test_redact_gui")
        test_logger.setLevel(logging.INFO)
        test_logger.propagate = False
        test_logger.addHandler(handler)
        try:
            test_logger.info("url=https://music.163.com?csrf_token=secretcsrf999999 MUSIC_U=secretmusicu888888")
        finally:
            test_logger.removeHandler(handler)
        _lvl, text = q.get_nowait()
        self.assertNotIn("secretcsrf999999", text)
        self.assertNotIn("secretmusicu888888", text)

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
                for bad_summary in (
                    RunSummary(exit_code=EXIT_OK, outcome=OUTCOME_PARTIAL_SUCCESS, base_submitted=1, failed_count=1, message="partial"),
                    RunSummary(exit_code=EXIT_OK, outcome=OUTCOME_PROTECTED_STOP, circuit_broken=True, message="cb"),
                    RunSummary(exit_code=EXIT_NEEDS_VERIFY, outcome=OUTCOME_NEEDS_VERIFY, needs_manual_verify=True, message="verify"),
                ):
                    with mock.patch("ncmp_auto.gui.messagebox.showwarning"), mock.patch("ncmp_auto.gui.messagebox.showerror"):
                        app._on_run_finished(bad_summary)
                    self.assertIsNone(app._autoclose_after_id)
                    self.assertNotEqual(app.card_state_var.get(), "已完成")
            finally:
                app._on_close()
                root_logger = logging.getLogger("ncmp_auto")
                for handler in list(root_logger.handlers):
                    handler.close()
                    root_logger.removeHandler(handler)

    def test_gui_corrupted_state_prompts_recovery_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "setting.yaml"
            data_dir = Path(tmp) / "data"
            log_dir = Path(tmp) / "logs"
            cfg = AppConfig(config_path=cfg_path)
            cfg.storage.data_dir = str(data_dir)
            cfg.logging.log_dir = str(log_dir)
            save_app_config(cfg)

            store = ProgressStore(data_dir)
            store.update_account_state("1001", "Alpha", last_weekly_score=33.0, score_week_id=get_week_id())
            store.update_account_state("1001", "Alpha", last_weekly_score=44.0, score_week_id=get_week_id())
            store.state_path.write_text("{corrupt", encoding="utf-8")

            root = tk.Tk()
            root.withdraw()
            try:
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=True) as ask_mock:
                    app = NcmpGuiApp(root, config_path=cfg_path)
                    try:
                        self.assertGreaterEqual(ask_mock.call_count, 1)
                        self.assertEqual(app.store.load_state()["accounts"]["1001"]["nickname"], "Alpha")
                    finally:
                        app._on_close()
                        root_logger = logging.getLogger("ncmp_auto")
                        for handler in list(root_logger.handlers):
                            handler.close()
                            root_logger.removeHandler(handler)
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    def test_workflows_do_not_upload_raw_logs_or_data_by_default(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        for wf_name in ("auto_score.yml", "refresh_cookie.yml"):
            content = (repo_root / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
            self.assertNotIn("\n            logs/\n", content)
            self.assertNotIn("\n            data/\n", content)
            self.assertNotIn("path: logs/", content)


class TestModernUiUpgrade(unittest.TestCase):
    """Comprehensive offline tests for the modular 8-page Tkinter/ttk desktop redesign."""

    def _cleanup_logger(self) -> None:
        root_logger = logging.getLogger("ncmp_auto")
        for handler in list(root_logger.handlers):
            handler.close()
            root_logger.removeHandler(handler)

    def _make_temp_cfg(self, tmp: str) -> tuple[Path, Path, Path]:
        cfg_path = Path(tmp) / "setting.yaml"
        data_dir = Path(tmp) / "data"
        log_dir = Path(tmp) / "logs"
        cfg = AppConfig(config_path=cfg_path)
        cfg.storage.data_dir = str(data_dir)
        cfg.logging.log_dir = str(log_dir)
        save_app_config(cfg)
        return cfg_path, data_dir, log_dir

    def test_eight_pages_navigation_theme_persistence_and_geometry_clamp(self) -> None:
        from ncmp_auto.ui.prefs import clamp_window_geometry, load_ui_prefs, save_ui_prefs, UiPreferences

        # Verify multi-monitor / out-of-bounds clamping
        w, h, x, y = clamp_window_geometry(500, 300, -900, 9999, 1920, 1080)
        self.assertGreaterEqual(w, 840)
        self.assertGreaterEqual(h, 560)
        self.assertEqual(x, 0)
        self.assertLess(y, 1080)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, data_dir, _log_dir = self._make_temp_cfg(tmp)
            save_ui_prefs(data_dir, UiPreferences(theme="dark", window_width=1280, window_height=800, window_x=40, window_y=30))

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                self.assertEqual(app.palette.name, "dark")
                self.assertEqual(len(app.notebook.tabs()), 8)
                for key in ("dashboard", "accounts", "calendar", "stats", "history", "schedule", "diagnostics", "settings"):
                    app.show_page(key)
                    self.assertEqual(app._active_page_key, key)

                # Switch to light and verify persistence
                app.set_theme_mode("light")
                self.assertEqual(app.palette.name, "light")
                reloaded = load_ui_prefs(data_dir)
                self.assertEqual(reloaded.theme, "light")

                # Dashboard unknown metrics strictly show 暂无数据
                self.assertEqual(app.card_weekly_var.get(), "暂无数据")
                self.assertEqual(app.card_period_var.get(), "暂无数据")
                self.assertEqual(app.card_next_run_var.get(), "暂无数据")
                self.assertEqual(app.last_run_badge_var.get(), "暂无数据")
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_dashboard_log_filter_and_offline_sim_last_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, _data_dir, _log_dir = self._make_temp_cfg(tmp)
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                app.dashboard_page.append_log_batch([
                    ("INFO", "[10:00:00] [INFO] info alpha"),
                    ("WARNING", "[10:00:01] [WARNING] warn beta"),
                    ("ERROR", "[10:00:02] [ERROR] err gamma"),
                ])
                app.log_level_filter_var.set("ERROR")
                app.dashboard_page._rerender_logs()
                txt = app.log_text.get("1.0", "end")
                self.assertIn("err gamma", txt)
                self.assertNotIn("info alpha", txt)
                self.assertNotIn("warn beta", txt)

                app.log_level_filter_var.set("全部")
                app.log_search_var.set("beta")
                app.dashboard_page._rerender_logs()
                txt2 = app.log_text.get("1.0", "end")
                self.assertIn("warn beta", txt2)
                self.assertNotIn("err gamma", txt2)

                # Offline sim finishes cleanly and updates last-run card
                app._on_run_finished(RunSummary(exit_code=EXIT_OK, dry_run=True, base_submitted=5, extra_submitted=15, message="模拟完成"))
                self.assertEqual(app.last_run_badge_var.get(), "演练完成")
                self.assertIn("模拟完成", app.last_run_summary_var.get())
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_calendar_bulk_confirm_error_day_and_tooltip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, data_dir, _log_dir = self._make_temp_cfg(tmp)
            today = now_cst().strftime("%Y-%m-%d")
            store = ProgressStore(data_dir)
            store.append_record(
                EvaluationRecord(
                    timestamp_cst=f"{today} 10:00:00",
                    date_cst=today,
                    week_id=get_week_id(),
                    user_id="1001",
                    nickname="Tester",
                    task_id="t1",
                    work_id="werr",
                    song_name="Uncertain Song",
                    task_kind="base",
                    score=4,
                    success=False,
                    receipt_code=-2,
                    receipt_message="timeout",
                )
            )
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                app.show_page("calendar")
                self.assertIn("单账号默认计划", app.cal_plan_source_var.get())

                # Verify today cell shows anomaly/pending verify color & tooltip
                found_tip = ""
                for key, cell in app._cal_cells.items():
                    if cell.get("date_str") == today:
                        found_tip = app.calendar_page._cell_tooltips.get(key, "")
                        self.assertIn("异常/待核对", found_tip)
                        self.assertEqual(
                            app.cal_canvas.itemcget(int(cell["status_id"]), "text"),  # type: ignore[arg-type]
                            "待核对",
                        )
                        break
                self.assertTrue(found_tip)

                # Declining bulk confirmation MUST NOT modify state.json
                app._shift_calendar_period(1)
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=False) as ask_mock:
                    app._set_period_all_rate_action()
                    app._clear_period_plan_action()
                    app._generate_random_period_plan_action()
                    self.assertEqual(ask_mock.call_count, 3)
                self.assertEqual(app.store.get_calendar_plan(), {})

                # Accepting confirmation writes plans
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=True):
                    app._set_period_all_rate_action()
                self.assertGreater(len(app.store.get_calendar_plan()), 0)
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_calendar_target_score_plan_dialog_and_apply(self) -> None:
        from ncmp_auto.config import load_config
        from ncmp_auto.ui.pages.calendar_page import TargetScoreDialog

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, _data_dir, _log_dir = self._make_temp_cfg(tmp)
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                app.show_page("calendar")
                app._shift_calendar_period(1)  # fully future period: 28 plannable days, score estimated from 0
                window = app.store.get_period_window(offset=1)
                page = app.calendar_page

                # Save a custom target score directly from the calendar toolbar
                app.cal_target_score_var.set("480")
                self.assertTrue(page.save_target_score_action())
                self.assertEqual(app.cfg.strategy.target_period_score, 480.0)
                self.assertEqual(app.var_target_period_score.get(), "480")
                self.assertEqual(load_config(cfg_path).strategy.target_period_score, 480.0)
                self.assertIn("目标 480 分", app.cal_summary_var.get())

                # Invalid target input shows error and does NOT overwrite saved target
                app.cal_target_score_var.set("0")
                with mock.patch("ncmp_auto.gui.messagebox.showerror") as err_mock:
                    self.assertFalse(page.save_target_score_action())
                    self.assertEqual(err_mock.call_count, 1)
                self.assertEqual(app.cfg.strategy.target_period_score, 480.0)

                # Dialog pre-fills saved target score (480) instead of hardcoded 340
                app.cal_target_score_var.set("480")
                dlg = TargetScoreDialog(page, app.palette, page, initial_target=480.0)
                self.assertEqual(dlg.target_var.get(), "480")
                self.assertIn("规划：评定", dlg.preview_var.get())
                dlg.target_var.set("abc")
                self.assertIn("⚠", dlg.preview_var.get())
                dlg.destroy()

                # Declining confirmation writes nothing and keeps saved target unchanged
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=False):
                    self.assertIsNone(page.apply_target_plan(420, 23, 1))
                self.assertEqual(app.store.get_calendar_plan(), {})
                self.assertEqual(app.cfg.strategy.target_period_score, 480.0)

                # Accepting confirmation writes plans AND persists new target score (420)
                with mock.patch("ncmp_auto.gui.messagebox.askyesno", return_value=True):
                    result = page.apply_target_plan(420, 23, 1)
                self.assertIsNotNone(result)
                self.assertEqual(app.cfg.strategy.target_period_score, 420.0)
                self.assertEqual(app.cal_target_score_var.get(), "420")
                self.assertEqual(app.var_target_period_score.get(), "420")
                self.assertEqual(load_config(cfg_path).strategy.target_period_score, 420.0)

                plan = app.store.get_calendar_plan()
                period_days = [d for wk in window.weeks for d in wk]
                rate_days = sum(1 for d in period_days if plan.get(d) == "manual_rate")
                self.assertGreaterEqual(rate_days * 23, 420)
                self.assertEqual(rate_days + sum(1 for d in period_days if plan.get(d) == "auto_skip"), 28)
                for wk in window.weeks:
                    self.assertLessEqual(sum(1 for d in wk if plan.get(d) == "auto_skip"), 2)
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_stats_charts_empty_state_and_history_pagination_mode_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, data_dir, _log_dir = self._make_temp_cfg(tmp)
            store = ProgressStore(data_dir)
            today = now_cst().strftime("%Y-%m-%d")
            wk = get_week_id()
            # Insert 60 real + 5 dry-run records to verify pagination & mode filtering
            for i in range(60):
                store.append_record(
                    EvaluationRecord(
                        timestamp_cst=f"{today} 09:{i % 60:02d}:00",
                        date_cst=today,
                        week_id=wk,
                        user_id="1001",
                        nickname="Alpha",
                        task_id="t1",
                        work_id=f"r{i}",
                        song_name=f"Real Song {i}",
                        task_kind="base" if i < 5 else "extra",
                        score=4,
                        success=True,
                        receipt_code=200,
                        receipt_message="ok",
                        dry_run=False,
                    )
                )
            for i in range(5):
                store.append_record(
                    EvaluationRecord(
                        timestamp_cst=f"{today} 10:0{i}:00",
                        date_cst=today,
                        week_id=wk,
                        user_id="1001",
                        nickname="Alpha",
                        task_id="t1",
                        work_id=f"d{i}",
                        song_name=f"Dry Song {i}",
                        task_kind="base",
                        score=4,
                        success=True,
                        receipt_code=0,
                        receipt_message="dry",
                        dry_run=True,
                    )
                )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                # Score chart MUST show empty state when no snapshots exist
                self.assertEqual(len(app.stats_page.score_chart._points), 0)
                self.assertEqual(app.stats_page.kpi_score_var.get(), "暂无数据")
                # Daily chart has bars drawn
                self.assertGreater(len(app.stats_page.daily_chart._points), 0)

                # Add a real snapshot and verify score chart plots it
                app.store.update_account_state("1001", "Alpha", last_weekly_score=48.0, last_period_score=180.0, score_week_id=wk)
                app._refresh_stats_view(force=True)
                self.assertEqual(len(app.stats_page.score_chart._points), 1)
                self.assertEqual(app.stats_page.kpi_score_var.get(), "48")

                # History pagination (page_size=50 -> 2 pages for 65 total rows)
                app.show_page("history")
                app.history_page_size_var.set("50")
                app.history_page._on_page_size_changed()
                self.assertEqual(len(app.history_tree.get_children()), 50)
                app.history_page.go_to_page(2)
                self.assertEqual(len(app.history_tree.get_children()), 15)

                # Filter dry-run only -> 5 rows
                app.history_mode_var.set("仅演练记录")
                app.history_page._reset_page_and_refresh()
                self.assertEqual(len(app.history_tree.get_children()), 5)

                # Filter real only -> 50 on page 1, 10 on page 2
                app.history_mode_var.set("仅正式记录")
                app.history_page._reset_page_and_refresh()
                self.assertEqual(len(app.history_tree.get_children()), 50)
                app.history_page.go_to_page(2)
                self.assertEqual(len(app.history_tree.get_children()), 10)
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_unsaved_settings_warning_and_timer_cleanup_on_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, _data_dir, _log_dir = self._make_temp_cfg(tmp)
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                self.assertFalse(app._settings_dirty)
                app.var_comment.set("unsaved change")
                self.assertTrue(app._settings_dirty)
                self.assertIn("settings", app.sidebar._dirty_keys)

                # Clicking close and choosing Cancel keeps window open
                with mock.patch("ncmp_auto.gui.messagebox.askyesnocancel", return_value=None):
                    closed = app._on_close(prompt_unsaved=True)
                self.assertFalse(closed)
                self.assertFalse(app._destroyed)

                # Choosing Discard closes cleanly and cancels ALL registered timers
                with mock.patch("ncmp_auto.gui.messagebox.askyesnocancel", return_value=False):
                    closed = app._on_close(prompt_unsaved=True)
                self.assertTrue(closed)
                self.assertTrue(app._destroyed)
                self.assertTrue(app._timers.closed)
                self.assertEqual(app._timers.active_names, [])
            finally:
                if not app._destroyed:
                    app._on_close()
                self._cleanup_logger()

    def test_config_validation_failure_does_not_corrupt_live_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, _data_dir, _log_dir = self._make_temp_cfg(tmp)
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                orig_min = app.cfg.strategy.score_min
                orig_max = app.cfg.strategy.score_max
                orig_delay = app.cfg.strategy.delay_min_sec

                app.var_score_min.set(5)
                app.var_score_max.set(2)
                app.var_delay_min.set("99")
                app.var_delay_max.set("10")
                with mock.patch("ncmp_auto.gui.messagebox.showerror") as err_mock:
                    saved = app._save_settings_action()
                self.assertFalse(saved)
                self.assertEqual(err_mock.call_count, 1)
                self.assertEqual(app.cfg.strategy.score_min, orig_min)
                self.assertEqual(app.cfg.strategy.score_max, orig_max)
                self.assertEqual(app.cfg.strategy.delay_min_sec, orig_delay)
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_history_search_decoupled_from_report_and_calendar_and_async_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, data_dir, _log_dir = self._make_temp_cfg(tmp)
            store = ProgressStore(data_dir)
            today = now_cst().strftime("%Y-%m-%d")
            wk = get_week_id()
            for idx, title in enumerate(("Alpha Jazz", "Beta LoFi"), start=1):
                store.append_record(
                    EvaluationRecord(
                        timestamp_cst=f"{today} 09:0{idx}:00",
                        date_cst=today,
                        week_id=wk,
                        user_id="1001",
                        nickname="Alpha",
                        task_id="t1",
                        work_id=f"w{idx}",
                        song_name=title,
                        task_kind="base",
                        score=4,
                        success=True,
                        receipt_code=200,
                        receipt_message="ok",
                    )
                )

            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                app.show_page("history")
                with mock.patch.object(app.store, "build_weekly_report", wraps=app.store.build_weekly_report) as rep_mock:
                    with mock.patch.object(app.calendar_page, "refresh_view", wraps=app.calendar_page.refresh_view) as cal_mock:
                        app.stats_search_var.set("LoFi")
                        app._on_history_search_now()
                        self.assertEqual(rep_mock.call_count, 0)
                        self.assertEqual(cal_mock.call_count, 0)
                self.assertEqual(len(app.history_tree.get_children()), 1)

                # Async CSV export writes off main thread and delivers callback via UI queue
                out_csv = Path(tmp) / "async_out.csv"
                done_evt: list[tuple[int, str]] = []
                th = app.controller.export_csv_async(
                    str(out_csv),
                    week_id=wk,
                    query="LoFi",
                    on_done=lambda cnt, path: done_evt.append((cnt, path)),
                )
                th.join(timeout=5.0)
                app._drain_ui_queue()
                self.assertEqual(len(done_evt), 1)
                self.assertEqual(done_evt[0][0], 1)
                self.assertTrue(out_csv.is_file())
                self.assertIn("Beta LoFi", out_csv.read_text(encoding="utf-8-sig"))
            finally:
                app._on_close()
                self._cleanup_logger()

    def test_v21_presets_onboarding_recovery_replan_and_accounts(self) -> None:
        from ncmp_auto.ui.prefs import load_ui_prefs

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path, data_dir, _log_dir = self._make_temp_cfg(tmp)
            root = tk.Tk()
            root.withdraw()
            app = NcmpGuiApp(root, config_path=cfg_path)
            try:
                # 1. Strategy preset fills form and marks settings dirty (does NOT auto-save)
                self.assertFalse(app._settings_dirty)
                self.assertTrue(app.apply_strategy_preset_to_form("full_score"))
                self.assertTrue(app._settings_dirty)
                self.assertEqual(app.var_target_period_score.get(), "520")
                self.assertFalse(app.var_random_skip_enabled.get())
                self.assertEqual(app.cfg.strategy.target_period_score, 340.0)

                # 2. Onboarding wizard skip flag persists cleanly in ui_prefs.json
                wiz = app.open_onboarding_wizard()
                wiz.skip_var.set(True)
                wiz._close()
                self.assertTrue(load_ui_prefs(data_dir).skip_onboarding)

                # 3. Dashboard recovery banner toggles cleanly for auth_expired & clears on reset
                app._show_recovery_for("auth_expired", "301 expired")
                self.assertTrue(bool(app.dashboard_page._recovery_card.winfo_manager()))
                app.dashboard_page.set_recovery_banner(False)
                self.assertFalse(bool(app.dashboard_page._recovery_card.winfo_manager()))

                # 4. Calendar observed rate & dynamic replan bar appear when behind target
                from ncmp_auto.config import upsert_cookie_account

                store = app.store
                upsert_cookie_account(
                    app.cfg,
                    music_u="mock_u",
                    name="Tester",
                    user_id="1001",
                    nickname="Tester",
                    set_active=True,
                )
                window = store.get_period_window(offset=0)
                d0 = window.weeks[0][0]
                d1 = window.weeks[0][1]
                store.update_account_state(
                    "1001", "Tester", last_period_score=20.0, last_period_index=window.period_index, sample_date_cst=d0
                )
                store.update_account_state(
                    "1001", "Tester", last_period_score=40.0, last_period_index=window.period_index, sample_date_cst=d1
                )
                store.append_record(
                    EvaluationRecord(
                        timestamp_cst=f"{d1} 10:00:00",
                        date_cst=d1,
                        week_id=get_week_id(),
                        user_id="1001",
                        nickname="Tester",
                        task_id="t1",
                        work_id="w_obs",
                        song_name="Obs Song",
                        task_kind="base",
                        score=4,
                        success=True,
                        receipt_code=200,
                        receipt_message="ok",
                    )
                )
                obs = app.calendar_page.observed_daily_pts()
                self.assertEqual(obs.rate, 20.0)

                # Future period all marked auto_skip triggers replan warning bar
                app._shift_calendar_period(1)
                w_next = store.get_period_window(offset=1)
                store.set_bulk_day_plans({d: "auto_skip" for wk in w_next.weeks for d in wk})
                app.calendar_page.refresh_view()
                self.assertTrue(bool(app.calendar_page._replan_row.winfo_manager()))

                # 5. Accounts table includes enabled & target columns and updates status correctly
                app.accounts_page.refresh_table()
                first_id = app.accounts_tree.get_children()[0]
                vals = app.accounts_tree.item(first_id, "values")
                self.assertEqual(len(vals), 9)
                self.assertEqual(vals[1], "启用")

                # 6. HistoryPage.refresh_from_store short-circuits identical queries
                app.history_page._last_query_sig = None
                with mock.patch.object(app.store, "query_records", wraps=app.store.query_records) as q_spy:
                    app.history_page.refresh_from_store()
                    app.history_page.refresh_from_store()
                    self.assertEqual(q_spy.call_count, 1)
                    store.append_record(
                        EvaluationRecord(
                            timestamp_cst=f"{d1} 10:05:00",
                            date_cst=d1,
                            week_id=get_week_id(),
                            user_id="1001",
                            nickname="Tester",
                            task_id="t1",
                            work_id="w_obs2",
                            song_name="Obs Song 2",
                            task_kind="base",
                            score=4,
                            success=True,
                            receipt_code=200,
                            receipt_message="ok",
                        )
                    )
                    app.history_page.refresh_from_store()
                    self.assertEqual(q_spy.call_count, 2)

                # 7. Dashboard surfaces and clears active risk cooldown banner
                app._clear_recovery_banner()
                store.set_risk_cooldown("1001", "Tester", 2.0, "unit risk cooldown")
                app._refresh_dashboard_cards()
                self.assertEqual(app._active_recovery_kind, "risk_cooldown")
                self.assertTrue(bool(app.dashboard_page._recovery_card.winfo_manager()))
                store.clear_risk_cooldown("1001")
                app._refresh_dashboard_cards()
                self.assertEqual(app._active_recovery_kind, "")
                self.assertFalse(bool(app.dashboard_page._recovery_card.winfo_manager()))

                # 8. Batch finish shows auth_expired recovery banner and clears on success
                from ncmp_auto.runner import (
                    EXIT_AUTH_EXPIRED,
                    OUTCOME_FAILED,
                    OUTCOME_SUCCESS,
                    BatchRunSummary,
                    RunSummary,
                )

                with mock.patch("ncmp_auto.gui.messagebox"):
                    app._on_batch_run_finished(
                        BatchRunSummary(
                            outcome=OUTCOME_FAILED,
                            exit_code=EXIT_AUTH_EXPIRED,
                            message="batch auth expired",
                            summaries=[RunSummary(exit_code=EXIT_AUTH_EXPIRED, outcome=OUTCOME_FAILED)],
                        )
                    )
                    self.assertEqual(app._active_recovery_kind, "auth_expired")
                    app._on_batch_run_finished(
                        BatchRunSummary(outcome=OUTCOME_SUCCESS, exit_code=0, message="batch ok")
                    )
                    self.assertEqual(app._active_recovery_kind, "")
            finally:
                app._on_close()
                self._cleanup_logger()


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
