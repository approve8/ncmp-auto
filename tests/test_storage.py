from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.storage import (
    EvaluationRecord,
    ProgressStore,
    format_interval_label,
    format_score_label,
    format_weekly_report,
    week_date_range,
)


class TestStorage(unittest.TestCase):
    def test_week_date_range(self) -> None:
        start, end = week_date_range("2026-W52")
        self.assertEqual(start, "2026-12-21")
        self.assertEqual(end, "2026-12-27")

    def test_append_state_and_weekly_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:15:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w1",
                    song_name="Song A",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:16:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w2",
                    song_name="Song B",
                    task_kind="extra",
                    score=5,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:17:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w3",
                    song_name="Song C",
                    task_kind="extra",
                    score=3,
                    success=False,
                    receipt_code=8821,
                    receipt_message="captcha",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-22 09:18:00",
                    date_cst="2026-12-22",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="测试用户",
                    task_id="t1",
                    work_id="w4",
                    song_name="Song D",
                    task_kind="extra",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="dry-run",
                    dry_run=True,
                )
            )
            store.update_account_state("1001", "测试用户", last_weekly_score=38.5, score_week_id="2026-W52")

            base_cnt, extra_cnt = store.get_today_counts("1001", "2026-12-22")
            self.assertEqual((base_cnt, extra_cnt), (1, 1))

            report = store.build_weekly_report("2026-W52")
            self.assertEqual(report.active_days, 1)
            self.assertEqual(report.base_count, 1)
            self.assertEqual(report.extra_count, 2)
            self.assertEqual(report.total_count, 3)
            self.assertEqual(report.success_count, 2)
            self.assertEqual(report.failed_count, 1)
            self.assertEqual(report.dry_run_count, 1)
            self.assertEqual(report.risk_events, 1)
            self.assertEqual(report.score_histogram, {4: 1, 5: 1})
            self.assertEqual(report.api_weekly_scores["1001"], 38.5)

            plain = format_weekly_report(report, markdown=False)
            md = format_weekly_report(report, markdown=True)
            self.assertIn("2026-W52", plain)
            self.assertIn("66.7%", plain)
            self.assertIn("### 音乐合伙人周报（2026-W52）", md)
            self.assertIn("测试用户: 38.5", md)

    def test_format_interval_label_and_avg_wait(self) -> None:
        r_first = EvaluationRecord(
            timestamp_cst="2026-12-23 09:32:29",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w1",
            song_name="A",
            task_kind="base",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
        )
        r_legacy = EvaluationRecord(
            timestamp_cst="2026-12-23 09:32:49",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w2",
            song_name="B",
            task_kind="base",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
        )
        r_exact = EvaluationRecord(
            timestamp_cst="2026-12-23 09:33:11",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w3",
            song_name="C",
            task_kind="extra",
            score=5,
            success=True,
            receipt_code=200,
            receipt_message="ok",
            wait_sec=22.4,
            is_long_pause=False,
        )
        r_long = EvaluationRecord(
            timestamp_cst="2026-12-23 09:34:00",
            date_cst="2026-12-23",
            week_id="2026-W52",
            user_id="1",
            nickname="U",
            task_id="t",
            work_id="w4",
            song_name="D",
            task_kind="extra",
            score=4,
            success=True,
            receipt_code=200,
            receipt_message="ok",
            wait_sec=49.6,
            is_long_pause=True,
        )
        self.assertEqual(format_interval_label(r_first, None), "-")
        self.assertEqual(format_interval_label(r_legacy, r_first), "~20s")
        self.assertEqual(format_interval_label(r_exact, r_legacy), "22.4s")
        self.assertEqual(format_interval_label(r_long, r_exact), "49.6s (长停顿)")

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            for rec in (r_first, r_legacy, r_exact, r_long):
                store.append_record(rec)
            report = store.build_weekly_report("2026-W52")
            self.assertAlmostEqual(report.avg_wait_sec or 0.0, 36.0, places=2)
            self.assertIn("36.0s", format_weekly_report(report, markdown=False))

    def test_period_anchor_calendar_plan_and_3d_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            # 2026-12-23 is Wednesday in week starting 2026-12-21; if week 3, period start Monday is 2026-12-07
            store.save_period_anchor(period=45, week_in_period=3, ref_date="2026-12-23")
            cur = store.get_period_window(offset=0, ref_date="2026-12-23")
            self.assertTrue(cur.is_synced)
            self.assertEqual(cur.period_index, 45)
            self.assertEqual(cur.start_date, "2026-12-07")
            self.assertEqual(cur.end_date, "2027-01-03")
            self.assertEqual(len(cur.weeks), 4)
            self.assertTrue(all(len(w) == 7 for w in cur.weeks))

            prev_p = store.get_period_window(offset=-1, ref_date="2026-12-23")
            next_p = store.get_period_window(offset=1, ref_date="2026-12-23")
            self.assertEqual(prev_p.period_index, 44)
            self.assertEqual(next_p.period_index, 46)
            self.assertEqual(next_p.start_date, "2027-01-04")

            store.set_day_plan("2026-12-24", "manual_skip")
            store.set_day_plan("2026-12-25", "auto_skip")
            store.set_day_plan("2026-12-26", "manual_rate")
            self.assertEqual(store.get_day_plan("2026-12-24"), "manual_skip")
            self.assertEqual(store.count_week_skips("2026-12-23"), 2)

            rec_3d = EvaluationRecord(
                timestamp_cst="2026-12-23 11:00:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1",
                nickname="U",
                task_id="t",
                work_id="w3d",
                song_name="3D Song",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
                dimension_scores={"词曲": 4, "编曲": 5, "演唱": 4},
            )
            self.assertEqual(format_score_label(rec_3d, compact=True), "4 (词4/编5/演4)")
            self.assertIn("词曲 4分", format_score_label(rec_3d, compact=False))
            store.append_record(rec_3d)
            loaded = store.load_records()
            self.assertEqual(loaded[0].dimension_scores, {"词曲": 4, "编曲": 5, "演唱": 4})
            report = store.build_weekly_report("2026-W52")
            self.assertEqual(report.multi_dim_count, 1)
            self.assertIn("三维度评定", format_weekly_report(report, markdown=False))

    def test_cache_incremental_read_csv_export_and_qualification_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            rec1 = EvaluationRecord(
                timestamp_cst="2026-12-23 11:00:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="Tester",
                task_id="t",
                work_id="w1",
                song_name="Alpha Song",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
                dimension_scores={"词曲": 4, "编曲": 5, "演唱": 4},
            )
            store.append_record(rec1)
            # Load hits cache and incremental append picks up rec2 without losing rec1
            self.assertEqual(len(store.load_records()), 1)
            seq_before = store.mutation_seq
            with store.history_path.open("a", encoding="utf-8") as fh:
                import json
                from dataclasses import asdict

                rec2 = EvaluationRecord(
                    timestamp_cst="2026-12-23 11:05:00",
                    date_cst="2026-12-23",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="Tester",
                    task_id="t",
                    work_id="w2",
                    song_name="Beta Track",
                    task_kind="extra",
                    score=5,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
                fh.write(json.dumps(asdict(rec2), ensure_ascii=False) + "\n")
            loaded = store.load_records()
            self.assertEqual([r.work_id for r in loaded], ["w1", "w2"])
            self.assertEqual(store.mutation_seq, seq_before)

            # Mutating returned load_state copy does not corrupt internal cache
            st = store.load_state()
            st["accounts"]["ghost"] = {"nickname": "ghost"}
            self.assertNotIn("ghost", store.load_state()["accounts"])

            # CSV export writes UTF-8 BOM and honors search query
            csv_path = Path(tmp) / "export.csv"
            cnt = store.export_records_csv(csv_path, week_id="2026-W52", query="Beta")
            self.assertEqual(cnt, 1)
            raw_bytes = csv_path.read_bytes()
            self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
            csv_text = raw_bytes.decode("utf-8-sig")
            self.assertIn("Beta Track", csv_text)
            self.assertNotIn("Alpha Song", csv_text)

            # Qualification guard triggers when projected period score falls below safety line
            store.save_period_anchor(period=10, week_in_period=4, ref_date="2027-01-02")
            store.update_account_state(
                "1001",
                "Tester",
                last_period_score=300.0,
                last_period_index=10,
                last_week_in_period=4,
            )
            at_risk, cur_pts, proj_pts = store.is_qualification_at_risk(
                "2027-01-02", "1001", est_daily_pts=23.0, safety_line=330.0
            )
            self.assertTrue(at_risk)
            self.assertEqual(cur_pts, 300.0)
            self.assertAlmostEqual(proj_pts, 323.0)

    def test_corrupted_state_raises_and_backup_recovery_works(self) -> None:
        from ncmp_auto.storage import StateCorruptedError, StatePermissionError, StateSchemaError
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            # First valid write creates state.json; second write creates state.json.bak
            store.update_account_state("1001", "Alpha", last_weekly_score=10.0, score_week_id="2026-W52")
            store.update_account_state("1001", "Alpha", last_weekly_score=20.0, score_week_id="2026-W52")
            self.assertTrue(store.has_valid_backup())

            # Corrupt state.json — must raise StateCorruptedError and NOT overwrite original
            store.state_path.write_text("{broken json", encoding="utf-8")
            with self.assertRaises(StateCorruptedError) as ctx:
                store.load_state()
            self.assertTrue(ctx.exception.backup_available)
            self.assertEqual(store.state_path.read_text(encoding="utf-8"), "{broken json")

            # Explicit backup recovery quarantines corrupted file and restores valid data
            archived = store.recover_state_from_backup()
            self.assertIsNotNone(archived)
            self.assertTrue(archived.is_file())
            self.assertEqual(store.load_state()["accounts"]["1001"]["nickname"], "Alpha")

            # Invalid schema (JSON list) raises StateSchemaError
            store.state_path.write_text("[]", encoding="utf-8")
            with self.assertRaises(StateSchemaError):
                store.load_state()

            # Reset quarantines corrupted file and initializes clean state
            archived2 = store.reset_corrupted_state()
            self.assertIsNotNone(archived2)
            self.assertEqual(store.load_state(), {"accounts": {}})

            # Permission error raises StatePermissionError distinctly (fresh uncached store)
            with mock.patch("pathlib.Path.open", side_effect=PermissionError("denied")):
                with self.assertRaises(StatePermissionError):
                    ProgressStore(tmp).load_state()

    def test_concurrent_state_mutations_do_not_clobber(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            s1 = ProgressStore(tmp)
            s2 = ProgressStore(tmp)
            s1.update_account_state("init", "Init")

            def _worker(store_obj: ProgressStore, prefix: str) -> None:
                for i in range(15):
                    store_obj.update_account_state(f"{prefix}_{i}", f"{prefix}_{i}")

            t1 = threading.Thread(target=_worker, args=(s1, "A"))
            t2 = threading.Thread(target=_worker, args=(s2, "B"))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            final_accounts = ProgressStore(tmp).load_state()["accounts"]
            for i in range(15):
                self.assertIn(f"A_{i}", final_accounts)
                self.assertIn(f"B_{i}", final_accounts)

    def test_history_without_trailing_newline_does_not_duplicate_on_incremental_read(self) -> None:
        import json
        from dataclasses import asdict

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            r1 = EvaluationRecord(
                timestamp_cst="2026-12-23 09:00:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="U",
                task_id="t",
                work_id="w1",
                song_name="First",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            r2 = EvaluationRecord(
                timestamp_cst="2026-12-23 09:01:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="U",
                task_id="t",
                work_id="w2",
                song_name="Second",
                task_kind="base",
                score=5,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            # Write r1 WITHOUT trailing newline
            store.history_path.write_text(json.dumps(asdict(r1), ensure_ascii=False), encoding="utf-8")
            self.assertEqual([r.work_id for r in store.load_records()], ["w1"])

            # append_record must insert newline separator and never duplicate w1
            store.append_record(r2)
            loaded = store.load_records()
            self.assertEqual([r.work_id for r in loaded], ["w1", "w2"])
            # Fresh store read must also yield exact 2 valid JSON lines
            self.assertEqual([r.work_id for r in ProgressStore(tmp).load_records()], ["w1", "w2"])

    def test_multi_account_calendar_skipped_and_strict_empty_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            store.set_day_plan("2026-12-29", "manual_skip")  # global
            store.set_day_plan("2026-12-30", "manual_skip", account_scope="acc_a")
            store.set_bulk_day_plans({"2026-12-31": "manual_rate"}, account_scope="acc_b")
            store.record_skipped_day("2026-12-28", "manual_skip")  # global skip

            # Global skip does not bleed into account-scoped skipped days
            self.assertEqual(store.get_skipped_days(account_scope="acc_a"), {})
            # Account A overrides / sees global fallback distinctly via get_day_plan_detail
            self.assertEqual(store.get_day_plan_detail("2026-12-29", account_scope="acc_a"), ("manual_skip", "global"))
            self.assertEqual(store.get_day_plan_detail("2026-12-30", account_scope="acc_a"), ("manual_skip", "account"))
            self.assertEqual(store.get_day_plan_detail("2026-12-30", account_scope="acc_b"), (None, "none"))
            self.assertEqual(store.get_day_plan("2026-12-31", account_scope="acc_b"), "manual_rate")

            # strict_empty prevents UID-less accounts from seeing other accounts' history/cooldown
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-23 09:00:00",
                    date_cst="2026-12-23",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="Alpha",
                    task_id="t",
                    work_id="w1",
                    song_name="Alpha Song",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.set_risk_cooldown("1001", "Alpha", 12.0, "captcha")
            self.assertEqual(store.get_completed_dates(user_id=None, strict_empty=True), set())
            self.assertIsNone(store.get_active_risk_cooldown(user_id=None, strict_empty=True))
            self.assertEqual(store.query_records(user_id=None, strict_empty=True), [])

    def test_weekly_report_uses_iso_week_snapshots_and_stable_user_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            # Two DIFFERENT accounts with the SAME nickname
            store.update_account_state("1001", "同名用户", last_weekly_score=40.0, score_week_id="2026-W52")
            store.update_account_state("1002", "同名用户", last_weekly_score=80.0, score_week_id="2026-W52")
            # Later week score must NOT bleed into 2026-W52
            store.update_account_state("1001", "同名用户", last_weekly_score=160.0, score_week_id="2026-W53")

            r_w52 = store.build_weekly_report("2026-W52")
            self.assertEqual(r_w52.api_weekly_scores["1001"], 40.0)
            self.assertEqual(r_w52.api_weekly_scores["1002"], 80.0)
            plain_w52 = format_weekly_report(r_w52, markdown=False)
            self.assertIn("1001", plain_w52)
            self.assertIn("1002", plain_w52)
            self.assertNotIn("160", plain_w52)

            # Week without snapshot must say 暂无数据 (never guess or copy latest)
            r_w50 = store.build_weekly_report("2026-W50")
            self.assertEqual(r_w50.api_weekly_scores, {})
            self.assertIn("暂无数据", format_weekly_report(r_w50, markdown=False))

            # query_records computes intervals per account independently
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-23 09:00:00",
                    date_cst="2026-12-23",
                    week_id="2026-W52",
                    user_id="1001",
                    nickname="同名用户",
                    task_id="t1",
                    work_id="a1",
                    song_name="A1",
                    task_kind="base",
                    score=4,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            store.append_record(
                EvaluationRecord(
                    timestamp_cst="2026-12-23 09:00:10",
                    date_cst="2026-12-23",
                    week_id="2026-W52",
                    user_id="1002",
                    nickname="同名用户",
                    task_id="t2",
                    work_id="b1",
                    song_name="B1",
                    task_kind="base",
                    score=5,
                    success=True,
                    receipt_code=200,
                    receipt_message="ok",
                )
            )
            rows = store.query_records(week_id="2026-W52")
            self.assertEqual([iv for _r, iv in rows], ["-", "-"])

    def test_history_fingerprint_detects_in_place_rewrite_and_truncation(self) -> None:
        import json
        from dataclasses import asdict

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            rec_a = EvaluationRecord(
                timestamp_cst="2026-12-23 09:00:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="Alpha",
                task_id="t1",
                work_id="w1",
                song_name="Original Song A",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            store.append_record(rec_a)
            self.assertEqual([r.song_name for r in store.load_records()], ["Original Song A"])

            # Rewrite SAME inode with equal-or-longer completely different content (head/tail fingerprint changes)
            rec_b = EvaluationRecord(
                timestamp_cst="2026-12-24 09:00:00",
                date_cst="2026-12-24",
                week_id="2026-W52",
                user_id="1001",
                nickname="Alpha",
                task_id="t1",
                work_id="w2",
                song_name="Replaced Song B LongName",
                task_kind="base",
                score=5,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            rec_c = EvaluationRecord(
                timestamp_cst="2026-12-24 09:01:00",
                date_cst="2026-12-24",
                week_id="2026-W52",
                user_id="1001",
                nickname="Alpha",
                task_id="t1",
                work_id="w3",
                song_name="Replaced Song C",
                task_kind="extra",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            with store.history_path.open("wb") as fh:
                fh.write((json.dumps(asdict(rec_b), ensure_ascii=False) + "\n").encode("utf-8"))
                fh.write((json.dumps(asdict(rec_c), ensure_ascii=False) + "\n").encode("utf-8"))
            self.assertEqual(
                [r.song_name for r in store.load_records()],
                ["Replaced Song B LongName", "Replaced Song C"],
            )

            # Truncate file to a single record
            with store.history_path.open("wb") as fh:
                fh.write((json.dumps(asdict(rec_c), ensure_ascii=False) + "\n").encode("utf-8"))
            self.assertEqual([r.song_name for r in store.load_records()], ["Replaced Song C"])

    def test_history_skips_malformed_lines_and_indexed_queries_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            store.data_dir.mkdir(parents=True, exist_ok=True)
            raw = (
                b"{broken json\n"
                b"\xff\xfe\x00invalid utf8\n"
                b'{"timestamp_cst":"2026-12-23 09:00:00","date_cst":"2026-12-23","week_id":"2026-W52","user_id":"1001","nickname":"Alpha","task_id":"t1","work_id":"w1","song_name":"Good One","task_kind":"base","score":"bad","success":true,"receipt_code":200,"receipt_message":"ok"}\n'
                b'{"timestamp_cst":"2026-12-23 09:00:30","date_cst":"2026-12-23","week_id":"2026-W52","user_id":"1001","nickname":"Alpha","task_id":"t1","work_id":"w2","song_name":"Dry Track","task_kind":"extra","score":5,"success":true,"receipt_code":200,"receipt_message":"dry","dry_run":true}\n'
                b'{"timestamp_cst":"2026-12-25 10:00:00","date_cst":"2026-12-25","week_id":"2026-W52","user_id":"1002","nickname":"Beta","task_id":"t2","work_id":"w3","song_name":"Later Real","task_kind":"base","score":4,"success":true,"receipt_code":200,"receipt_message":"ok"}\n'
            )
            store.history_path.write_bytes(raw)
            recs = store.load_records()
            self.assertEqual(len(recs), 3)
            self.assertEqual(store.malformed_line_count, 2)
            # First record bad score coerced safely; second computes fast-path delta ~30s
            self.assertEqual(recs[0].score, 0)
            self.assertEqual([iv for _r, iv in store.query_records(user_id="1001")], ["-", "~30s"])
            self.assertEqual(
                [r.song_name for r, _iv in store.query_records(only_dry_run=True)],
                ["Dry Track"],
            )
            self.assertEqual(
                [r.song_name for r, _iv in store.query_records(start_date="2026-12-24", end_date="2026-12-26")],
                ["Later Real"],
            )
            self.assertEqual(
                [r.song_name for r in store.get_records_for_dates(["2026-12-23"], user_id="1001")],
                ["Good One", "Dry Track"],
            )

    def test_lazy_indexes_incremental_append_mixed_case_work_id_and_reverse_csv(self) -> None:
        import csv
        import json
        from dataclasses import asdict

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            hs = store.history_store
            store.data_dir.mkdir(parents=True, exist_ok=True)
            r1 = EvaluationRecord(
                timestamp_cst="2026-12-23 09:00:00",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="Alpha",
                task_id="t1",
                work_id="Work_ABC",
                song_name="First Mix",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
                dimension_scores={"词曲": 4, "编曲": 5, "演唱": 4},
            )
            r2 = EvaluationRecord(
                timestamp_cst="2026-12-23 09:00:25",
                date_cst="2026-12-23",
                week_id="2026-W52",
                user_id="1001",
                nickname="Alpha",
                task_id="t1",
                work_id="w_lower",
                song_name="Second Legacy",
                task_kind="extra",
                score=5,
                success=True,
                receipt_code=200,
                receipt_message="ok",
            )
            r3 = EvaluationRecord(
                timestamp_cst="2026-12-24 10:00:00",
                date_cst="2026-12-24",
                week_id="2026-W52",
                user_id="1002",
                nickname="Beta",
                task_id="t2",
                work_id="w_tail",
                song_name="Tail Song",
                task_kind="extra",
                score=3,
                success=True,
                receipt_code=200,
                receipt_message="ok",
                wait_sec=21.5,
                is_long_pause=True,
            )
            # First two committed (with \n), last record left as tail (no trailing \n)
            raw = (
                json.dumps(asdict(r1), ensure_ascii=False)
                + "\n"
                + json.dumps(asdict(r2), ensure_ascii=False)
                + "\n"
                + json.dumps(asdict(r3), ensure_ascii=False)
            )
            store.history_path.write_text(raw, encoding="utf-8")

            # After load_records() and unfiltered query, lazy secondary indexes stay unbuilt
            self.assertEqual(len(store.load_records()), 3)
            self.assertIsNone(hs._by_week)
            self.assertIsNone(hs._by_date)
            self.assertIsNone(hs._by_user)
            self.assertIsNone(hs._completed_dates_all)

            # Mixed-case work_id matches case-insensitive query without building indexes
            m_mixed = store.query_records(query="work_abc")
            self.assertEqual([(r.work_id, iv) for r, iv in m_mixed], [("Work_ABC", "-")])
            self.assertIsNone(hs._by_week)

            # Reverse CSV export includes tail record first, BOM, 3D scores, and legacy/exact intervals
            rev_csv = Path(tmp) / "rev.csv"
            cnt = store.export_records_csv(rev_csv, reverse_order=True)
            self.assertEqual(cnt, 3)
            self.assertTrue(rev_csv.read_bytes().startswith(b"\xef\xbb\xbf"))
            with rev_csv.open("r", encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 4)
            self.assertEqual([row[7] for row in rows[1:]], ["w_tail", "w_lower", "Work_ABC"])
            self.assertEqual(rows[1][10], "21.5s (长停顿)")
            self.assertEqual(rows[2][10], "~25s")
            self.assertEqual(rows[3][10], "-")
            self.assertEqual(rows[3][9], "词曲:4 / 编曲:5 / 演唱:4")

            # Materialize all lazy indexes, then add trailing newline & append r4 incrementally
            self.assertEqual(store.get_available_weeks(), ["2026-W52"])
            self.assertEqual(len(store.get_records_for_dates(["2026-12-23"])), 2)
            self.assertEqual(len(store.query_records(user_id="1001")), 2)
            self.assertEqual(store.get_completed_dates("1001"), {"2026-12-23"})
            self.assertIsNotNone(hs._by_week)
            self.assertIsNotNone(hs._by_date)
            self.assertIsNotNone(hs._by_user)

            # Rewrite clean newline-terminated file to test fast-path _append_committed index sync
            store.history_path.write_text(raw + "\n", encoding="utf-8")
            self.assertEqual(len(store.load_records()), 3)
            self.assertEqual(store.get_available_weeks(), ["2026-W52"])
            self.assertEqual(len(store.get_records_for_dates(["2026-12-24"])), 1)
            self.assertEqual(len(store.query_records(user_id="1002")), 1)
            self.assertEqual(store.get_completed_dates("1002"), {"2026-12-24"})

            r4 = EvaluationRecord(
                timestamp_cst="2026-12-29 11:00:00",
                date_cst="2026-12-29",
                week_id="2026-W53",
                user_id="1002",
                nickname="Beta",
                task_id="t3",
                work_id="w_new",
                song_name="New Week Track",
                task_kind="base",
                score=4,
                success=True,
                receipt_code=200,
                receipt_message="ok",
                wait_sec=21.5,
                is_long_pause=True,
            )
            store.append_record(r4)
            self.assertEqual(store.get_available_weeks(), ["2026-W53", "2026-W52"])
            self.assertEqual([r.work_id for r in store.get_records_for_dates(["2026-12-29"])], ["w_new"])
            self.assertEqual(
                [(r.work_id, iv) for r, iv in store.query_records(user_id="1002")],
                [("w_tail", "21.5s (长停顿)"), ("w_new", "21.5s (长停顿)")],
            )
            self.assertEqual(store.get_completed_dates("1002"), {"2026-12-24", "2026-12-29"})

    def test_state_store_skips_redundant_backup_checks_and_prunes_daily_counts(self) -> None:
        import json
        from datetime import date, timedelta
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            store = ProgressStore(tmp)
            # Seed initial state.json and rolling backup
            store.update_account_state("1001", "Alpha", increment_date="2026-01-01", increment_kind="base")
            store.update_account_state("1001", "Alpha", increment_date="2026-01-02", increment_kind="base")
            self.assertTrue(store.has_valid_backup())

            with mock.patch.object(
                store.state_store,
                "has_valid_backup",
                wraps=store.state_store.has_valid_backup,
            ) as spy:
                store.update_account_state("1001", "Alpha", increment_date="2026-01-03", increment_kind="extra")
                self.assertEqual(spy.call_count, 0)

            bak = json.loads(store.backup_state_path.read_text(encoding="utf-8"))
            self.assertIn("2026-01-02", bak["accounts"]["1001"]["daily_counts"])
            self.assertNotIn("2026-01-03", bak["accounts"]["1001"]["daily_counts"])

            # Seed >200 daily_counts entries and trigger pruning on next update
            start = date(2026, 1, 1)
            old_dates = [(start + timedelta(days=i)).isoformat() for i in range(205)]
            store.mutate_state(
                lambda st: st["accounts"]["1001"].update(
                    {"daily_counts": {d: {"base": 1, "extra": 0} for d in old_dates}}
                )
            )
            newest = (start + timedelta(days=205)).isoformat()
            store.update_account_state("1001", "Alpha", increment_date=newest, increment_kind="base")
            daily = store.load_state()["accounts"]["1001"]["daily_counts"]
            self.assertEqual(len(daily), 180)
            self.assertNotIn(old_dates[0], daily)
            self.assertIn(newest, daily)


if __name__ == "__main__":
    unittest.main()
