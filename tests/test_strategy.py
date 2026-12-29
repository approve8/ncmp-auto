from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.api import PartnerWork
from ncmp_auto.config import StrategyConfig
from ncmp_auto.strategy import RatingStrategy


class TestStrategy(unittest.TestCase):
    def test_score_bounds_and_weights(self) -> None:
        cfg = StrategyConfig(score_min=3, score_max=5, score_weights=[0.0, 1.0, 0.0], delay_min_sec=2.0, delay_max_sec=5.0)
        strategy = RatingStrategy(cfg, rng=random.Random(42))
        for _ in range(20):
            self.assertEqual(strategy.pick_score(), 4)
            delay = strategy.pick_delay()
            self.assertGreaterEqual(delay, 2.0)
            self.assertLessEqual(delay, 5.0)

    def test_build_payload_fields(self) -> None:
        cfg = StrategyConfig(
            score_min=5,
            score_max=5,
            tags=["流行"],
            custom_tags=["好听"],
            comment="test",
            sync_yun_circle=True,
        )
        strategy = RatingStrategy(cfg, rng=random.Random(1))
        decision = strategy.build_payload(PartnerWork(task_id="t", work_id="w"))
        self.assertEqual(decision.score, 5)
        self.assertEqual(decision.tags, ["流行"])
        self.assertEqual(decision.custom_tags, ["好听"])
        self.assertEqual(decision.comment, "test")
        self.assertTrue(decision.sync_yun_circle)

    def test_invalid_ranges_raise(self) -> None:
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(score_min=5, score_max=3))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(score_min=0, score_max=5))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(score_min=3, score_max=5, score_weights=[1.0, 1.0]))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(score_min=3, score_max=5, score_weights=[0.0, 0.0, 0.0]))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(long_pause_prob=1.5))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(long_pause_min_sec=20.0, long_pause_max_sec=10.0))
        with self.assertRaises(ValueError):
            RatingStrategy(StrategyConfig(max_consecutive_same_score=-1))

    def test_anti_streak_prevents_long_identical_runs(self) -> None:
        cfg = StrategyConfig(
            score_min=3,
            score_max=5,
            score_weights=[0.25, 0.5, 0.25],
            max_consecutive_same_score=2,
        )
        strategy = RatingStrategy(cfg, rng=random.Random(7))
        scores = [strategy.pick_score() for _ in range(80)]
        max_run = 1
        cur_run = 1
        for prev, cur in zip(scores, scores[1:]):
            if cur == prev:
                cur_run += 1
                max_run = max(max_run, cur_run)
            else:
                cur_run = 1
        self.assertLessEqual(max_run, 2)

        # Single positive weight must remain deterministic even with anti-streak enabled
        single_cfg = StrategyConfig(
            score_min=3,
            score_max=5,
            score_weights=[0.0, 1.0, 0.0],
            max_consecutive_same_score=1,
        )
        single_strategy = RatingStrategy(single_cfg, rng=random.Random(7))
        self.assertEqual([single_strategy.pick_score() for _ in range(10)], [4] * 10)

    def test_pick_song_delay_first_and_long_pause(self) -> None:
        cfg_zero = StrategyConfig(delay_min_sec=0.0, delay_max_sec=0.0, long_pause_prob=1.0)
        self.assertEqual(RatingStrategy(cfg_zero).pick_song_delay(is_first=True), (0.0, False))
        self.assertEqual(RatingStrategy(cfg_zero).pick_song_delay(is_first=False), (0.0, False))
        self.assertEqual(RatingStrategy(cfg_zero).pick_batch_transition_delay(), 0.0)

        cfg_first = StrategyConfig(
            delay_min_sec=10.0,
            delay_max_sec=10.0,
            first_delay_enabled=True,
            long_pause_prob=1.0,
            long_pause_min_sec=5.0,
            long_pause_max_sec=5.0,
        )
        s_first = RatingStrategy(cfg_first, rng=random.Random(1))
        self.assertEqual(s_first.pick_song_delay(is_first=True), (10.0, False))
        self.assertEqual(s_first.pick_song_delay(is_first=False), (15.0, True))

        cfg_no_first = StrategyConfig(
            delay_min_sec=10.0,
            delay_max_sec=10.0,
            first_delay_enabled=False,
            long_pause_prob=0.0,
        )
        s_no_first = RatingStrategy(cfg_no_first, rng=random.Random(1))
        self.assertEqual(s_no_first.pick_song_delay(is_first=True), (0.0, False))
        self.assertEqual(s_no_first.pick_song_delay(is_first=False), (10.0, False))

    def test_pick_dimension_scores_correlated_and_anti_streak(self) -> None:
        cfg = StrategyConfig(
            score_min=3,
            score_max=5,
            score_weights=[0.25, 0.5, 0.25],
            enable_multi_dimension=True,
            multi_dim_prob=1.0,
            multi_dimension_names=["词曲", "编曲", "演唱"],
        )
        strategy = RatingStrategy(cfg, rng=random.Random(123))
        tuples = []
        for _ in range(40):
            overall, dims = strategy.pick_dimension_scores()
            self.assertEqual(list(dims.keys()), ["词曲", "编曲", "演唱"])
            vals = list(dims.values())
            for v in vals:
                self.assertTrue(3 <= v <= 5)
            self.assertEqual(overall, max(3, min(5, int(sum(vals) / len(vals) + 0.5))))
            tuples.append(tuple(vals))

        # Must NOT be robotically all-identical across songs
        non_uniform = sum(1 for t in tuples if len(set(t)) > 1)
        self.assertGreater(non_uniform, 15)

        # Ensure multi-dim adds thinking delay over single-dimension delay
        cfg_d = StrategyConfig(
            delay_min_sec=10.0,
            delay_max_sec=10.0,
            long_pause_prob=0.0,
            multi_dim_extra_delay_min_sec=4.0,
            multi_dim_extra_delay_max_sec=8.0,
        )
        sd = RatingStrategy(cfg_d, rng=random.Random(1))
        base_delay, _ = sd.pick_song_delay(is_first=False, is_multi_dim=False)
        multi_delay, _ = sd.pick_song_delay(is_first=False, is_multi_dim=True)
        self.assertEqual(base_delay, 10.0)
        self.assertGreaterEqual(multi_delay, 14.0)
        self.assertLessEqual(multi_delay, 18.0)

    def test_random_skip_and_period_plan_weekly_cap(self) -> None:
        cfg = StrategyConfig(
            random_skip_enabled=True,
            random_skip_prob=1.0,
            max_skip_days_per_week=2,
        )
        strategy = RatingStrategy(cfg, rng=random.Random(99))
        self.assertTrue(strategy.should_skip_day(week_skips_so_far=0))
        self.assertTrue(strategy.should_skip_day(week_skips_so_far=1))
        self.assertFalse(strategy.should_skip_day(week_skips_so_far=2))

        weeks = [
            [f"2026-12-{7 + w * 7 + d:02d}" for d in range(7)]
            for w in range(3)
        ] + [[f"2026-12-{28 + d:02d}" for d in range(4)] + [f"2027-01-0{1 + d}" for d in range(3)]]
        plan = strategy.generate_period_plan(weeks, today_str="2026-12-07")
        self.assertEqual(len(plan), 28)
        for wk in weeks:
            wk_skips = sum(1 for d in wk if plan[d] == "auto_skip")
            self.assertEqual(wk_skips, 2)


if __name__ == "__main__":
    unittest.main()
