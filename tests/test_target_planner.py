from __future__ import annotations

import random
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.target_planner import RATE_MODE, SKIP_MODE, plan_period_for_target

START = date(2027, 1, 4)  # Monday
WEEKS = [[(START + timedelta(days=w * 7 + i)).isoformat() for i in range(7)] for w in range(4)]


class TestTargetPlanner(unittest.TestCase):
    def test_exact_days_plus_buffer_reach_target(self) -> None:
        r = plan_period_for_target(
            WEEKS, today_str=WEEKS[0][0], target_score=340, current_score=0, daily_pts=23,
            max_skip_per_week=7, buffer_days=1, rng=random.Random(1),
        )
        self.assertTrue(r.feasible)
        self.assertEqual(r.min_days, 15)  # ceil(340 / 23)
        self.assertEqual(r.rate_days, 16)
        self.assertEqual(r.skip_days, 12)
        self.assertGreaterEqual(r.projected_score, 340)
        self.assertEqual(sum(1 for m in r.plan.values() if m == RATE_MODE), 16)

    def test_weekly_cap_limits_rest_days_and_never_drops_below_target(self) -> None:
        for seed in range(20):
            r = plan_period_for_target(
                WEEKS, today_str=WEEKS[0][0], target_score=200, current_score=0, daily_pts=23,
                max_skip_per_week=2, rng=random.Random(seed),
            )
            for wk in WEEKS:
                self.assertLessEqual(sum(1 for d in wk if r.plan[d] == SKIP_MODE), 2)
            self.assertGreaterEqual(r.projected_score, 200)

    def test_rest_days_avoid_back_to_back_when_possible(self) -> None:
        r = plan_period_for_target(
            WEEKS, today_str=WEEKS[0][0], target_score=460, current_score=0, daily_pts=23,
            max_skip_per_week=7, buffer_days=0, rng=random.Random(3),
        )
        skips = sorted(d for d, m in r.plan.items() if m == SKIP_MODE)
        self.assertEqual(len(skips), 8)
        for a, b in zip(skips, skips[1:]):
            self.assertNotEqual((date.fromisoformat(b) - date.fromisoformat(a)).days, 1)

    def test_infeasible_target_plans_every_remaining_day(self) -> None:
        r = plan_period_for_target(
            WEEKS, today_str=WEEKS[0][0], target_score=1000, current_score=0, daily_pts=23,
        )
        self.assertFalse(r.feasible)
        self.assertEqual(r.rate_days, 28)
        self.assertEqual(r.max_reachable, 644)

    def test_mid_period_uses_current_score_and_skips_done_or_past_days(self) -> None:
        today = WEEKS[1][2]
        r = plan_period_for_target(
            WEEKS, today_str=today, target_score=340, current_score=200, daily_pts=23,
            completed_dates={today}, max_skip_per_week=7, rng=random.Random(5),
        )
        self.assertTrue(all(d > today for d in r.plan))
        self.assertEqual(r.remaining_days, 18)
        self.assertEqual(r.min_days, 7)  # ceil(140 / 23)
        self.assertEqual(r.rate_days, 8)

    def test_past_skips_count_toward_weekly_cap(self) -> None:
        today = WEEKS[0][3]
        r = plan_period_for_target(
            WEEKS, today_str=today, target_score=1, current_score=0, daily_pts=23,
            past_skip_dates={WEEKS[0][0], WEEKS[0][1]}, max_skip_per_week=2, rng=random.Random(0),
        )
        self.assertFalse(any(r.plan[d] == SKIP_MODE for d in WEEKS[0] if d >= today))

    def test_invalid_inputs_raise(self) -> None:
        with self.assertRaises(ValueError):
            plan_period_for_target(WEEKS, today_str=WEEKS[0][0], target_score=340, current_score=0, daily_pts=0)
        with self.assertRaises(ValueError):
            plan_period_for_target(WEEKS, today_str=WEEKS[0][0], target_score=0, current_score=0, daily_pts=10)

    def test_observed_daily_rate_and_dynamic_replan_status(self) -> None:
        from ncmp_auto.target_planner import estimate_observed_daily_pts, evaluate_target_progress

        # Single sample -> insufficient, never fabricate
        one = estimate_observed_daily_pts(
            [{"date": WEEKS[0][0], "period_index": 5, "score": 20.0}],
            completed_dates={WEEKS[0][0]},
            period_index=5,
        )
        self.assertIsNone(one.rate)
        self.assertIn("样本不足", one.source_label)

        # Two samples across 2 completed days with +40 pts -> 20.0 pts/day
        obs = estimate_observed_daily_pts(
            [
                {"date": WEEKS[0][0], "period_index": 5, "score": 20.0},
                {"date": WEEKS[0][2], "period_index": 5, "score": 60.0},
                {"date": WEEKS[0][2], "period_index": 4, "score": 999.0},  # other period ignored
            ],
            completed_dates={WEEKS[0][0], WEEKS[0][1], WEEKS[0][2]},
            period_index=5,
        )
        self.assertEqual(obs.rate, 20.0)
        self.assertEqual(obs.completed_days_between, 2)
        self.assertIn("本期实测 20 分/天", obs.source_label)

        # Falling behind because too many remaining days are marked auto_skip triggers needs_replan
        today = WEEKS[2][0]
        eff_plan = {d: "auto_skip" for wk in WEEKS[2:] for d in wk}
        prog = evaluate_target_progress(
            WEEKS,
            today_str=today,
            target_score=340,
            current_score=200,
            score_source="官方本期积分",
            daily_pts=20.0,
            completed_dates=set(),
            effective_plan=eff_plan,
        )
        self.assertFalse(prog.on_track)
        self.assertTrue(prog.feasible)
        self.assertTrue(prog.needs_replan)
        self.assertEqual(prog.remaining_days, 14)
        self.assertEqual(prog.planned_rate_days, 0)


if __name__ == "__main__":
    unittest.main()
