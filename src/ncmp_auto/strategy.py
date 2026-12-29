"""Configurable scoring, anti-streak, shuffling, and human-like pacing strategy."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from .api import PartnerWork
from .config import StrategyConfig


@dataclass
class EvaluationDecision:
    score: int
    tags: list[str] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)
    comment: str = ""
    sync_yun_circle: bool = False
    is_multi_dimension: bool = False
    dimension_scores: dict[str, int] | None = None
    dimension_payload: list[dict[str, Any]] | None = None


class RatingStrategy:
    """Chooses rating scores (single & 3D, with anti-streak protection), order, day-skip, and delays."""

    def __init__(self, config: StrategyConfig, rng: random.Random | None = None) -> None:
        self.config = config
        self._rng = rng or random.Random()
        self._recent_scores: list[int] = []
        self._recent_dim_tuples: list[tuple[int, ...]] = []

        score_min = int(config.score_min)
        score_max = int(config.score_max)
        if not (1 <= score_min <= 5 and 1 <= score_max <= 5):
            raise ValueError(f"评分范围必须在 1~5 之间，当前为 [{score_min}, {score_max}]")
        if score_min > score_max:
            raise ValueError(f"score_min ({score_min}) 不能大于 score_max ({score_max})")

        self.score_min = score_min
        self.score_max = score_max
        self.score_choices = list(range(score_min, score_max + 1))

        if config.score_weights is not None:
            if len(config.score_weights) != len(self.score_choices):
                raise ValueError(
                    f"score_weights 长度 ({len(config.score_weights)}) 必须与评分范围 "
                    f"[{score_min}..{score_max}] 长度 ({len(self.score_choices)}) 一致"
                )
            if any(w < 0 for w in config.score_weights) or sum(config.score_weights) <= 0:
                raise ValueError("score_weights 必须为非负数且总和大于 0")
            self.score_weights = [float(w) for w in config.score_weights]
        elif (score_min, score_max) == (3, 5):
            self.score_weights = [0.25, 0.50, 0.25]
        else:
            self.score_weights = [1.0] * len(self.score_choices)

        self.delay_min_sec = max(0.0, float(config.delay_min_sec))
        self.delay_max_sec = max(self.delay_min_sec, float(config.delay_max_sec))

        self.long_pause_prob = float(config.long_pause_prob)
        if not (0.0 <= self.long_pause_prob <= 1.0):
            raise ValueError(f"long_pause_prob 必须在 0~1 之间，当前为 {self.long_pause_prob}")

        self.long_pause_min_sec = float(config.long_pause_min_sec)
        self.long_pause_max_sec = float(config.long_pause_max_sec)
        if self.long_pause_min_sec < 0 or self.long_pause_max_sec < self.long_pause_min_sec:
            raise ValueError(
                f"长停顿区间非法: [{self.long_pause_min_sec}, {self.long_pause_max_sec}]"
            )

        self.max_consecutive_same_score = int(config.max_consecutive_same_score)
        if self.max_consecutive_same_score < 0:
            raise ValueError(
                f"max_consecutive_same_score 不能为负数，当前为 {self.max_consecutive_same_score}"
            )

        self.random_skip_prob = float(config.random_skip_prob)
        if not (0.0 <= self.random_skip_prob <= 1.0):
            raise ValueError(f"random_skip_prob 必须在 0~1 之间，当前为 {self.random_skip_prob}")

        self.max_skip_days_per_week = int(config.max_skip_days_per_week)
        if not (0 <= self.max_skip_days_per_week <= 7):
            raise ValueError(f"max_skip_days_per_week 必须在 0~7 之间，当前为 {self.max_skip_days_per_week}")

        self.multi_dim_prob = float(config.multi_dim_prob)
        if not (0.0 <= self.multi_dim_prob <= 1.0):
            raise ValueError(f"multi_dim_prob 必须在 0~1 之间，当前为 {self.multi_dim_prob}")

        raw_names = config.multi_dimension_names or ["词曲", "编曲", "演唱"]
        cleaned_names = [str(x).strip() for x in raw_names if str(x).strip()]
        self.multi_dimension_names = cleaned_names or ["词曲", "编曲", "演唱"]

        self.multi_dim_extra_delay_min_sec = float(config.multi_dim_extra_delay_min_sec)
        self.multi_dim_extra_delay_max_sec = float(config.multi_dim_extra_delay_max_sec)
        if (
            self.multi_dim_extra_delay_min_sec < 0
            or self.multi_dim_extra_delay_max_sec < self.multi_dim_extra_delay_min_sec
        ):
            raise ValueError(
                f"三维度额外停顿区间非法: [{self.multi_dim_extra_delay_min_sec}, {self.multi_dim_extra_delay_max_sec}]"
            )

    def pick_score(self) -> int:
        """Sample an integer score with optional anti-streak protection."""
        choices = self.score_choices
        weights = self.score_weights
        positive_count = sum(1 for w in weights if w > 0)

        if (
            self.max_consecutive_same_score > 0
            and positive_count >= 2
            and len(self._recent_scores) >= self.max_consecutive_same_score
        ):
            tail = self._recent_scores[-self.max_consecutive_same_score :]
            if len(set(tail)) == 1:
                repeated = tail[0]
                filtered = [
                    (c, w) for c, w in zip(choices, weights) if c != repeated and w > 0
                ]
                if filtered:
                    choices = [c for c, _ in filtered]
                    weights = [w for _, w in filtered]

        score = self._rng.choices(choices, weights=weights, k=1)[0]
        self._recent_scores.append(score)
        return score

    def should_skip_day(self, *, week_skips_so_far: int = 0) -> bool:
        """Return True if today should be randomly skipped without breaking the weekly cap."""
        if not self.config.random_skip_enabled or self.random_skip_prob <= 0:
            return False
        if week_skips_so_far >= self.max_skip_days_per_week:
            return False
        return self._rng.random() < self.random_skip_prob

    def generate_period_plan(
        self,
        period_weeks: list[list[str]],
        *,
        completed_dates: set[str] | None = None,
        existing_past_skips: set[str] | None = None,
        today_str: str | None = None,
        force_enable: bool = False,
    ) -> dict[str, str]:
        """Generate a 4-week random rest/rate plan respecting `max_skip_days_per_week`."""
        done = completed_dates or set()
        past_skips = existing_past_skips or set()
        prob = self.random_skip_prob if (self.config.random_skip_enabled or force_enable) else 0.0
        if force_enable and prob <= 0:
            prob = 0.15

        plan: dict[str, str] = {}
        for week in period_weeks:
            already_skipped = sum(
                1 for d in week if d in past_skips and (today_str is not None and d < today_str)
            )
            eligible = [
                d for d in week if d not in done and (today_str is None or d >= today_str)
            ]
            shuffled = self._rng.sample(eligible, k=len(eligible)) if len(eligible) > 1 else list(eligible)
            skips = already_skipped
            for day_str in shuffled:
                if prob > 0 and skips < self.max_skip_days_per_week and self._rng.random() < prob:
                    plan[day_str] = "auto_skip"
                    skips += 1
                else:
                    plan[day_str] = "auto_rate"
        return plan

    def pick_dimension_scores(self, dim_names: list[str] | None = None) -> tuple[int, dict[str, int]]:
        """Sample correlated, human-like sub-scores across 3 dimensions around a latent quality anchor."""
        names = list(dim_names or self.multi_dimension_names)
        anchor = self.pick_score()
        if self.score_min == self.score_max or len(names) <= 1:
            vals = [anchor] * len(names)
        else:
            vals = [anchor] * len(names)
            recent_tail = set(self._recent_dim_tuples[-2:])
            for _attempt in range(6):
                candidate = [anchor] * len(names)
                if self._rng.random() >= 0.25:
                    num_perturb = 1 if len(names) == 2 else self._rng.choice((1, 2))
                    indices = self._rng.sample(range(len(names)), k=min(num_perturb, len(names)))
                    for idx in indices:
                        if anchor >= self.score_max:
                            delta = -1
                        elif anchor <= self.score_min:
                            delta = 1
                        else:
                            delta = self._rng.choice((-1, 1))
                        val = max(self.score_min, min(self.score_max, anchor + delta))
                        candidate[idx] = val
                    # Avoid contradictory extremes like (3, 5, 3) on middle anchor ~90% of the time.
                    if max(candidate) - min(candidate) > 1 and self._rng.random() < 0.9:
                        target_hi = anchor + 1 if anchor < self.score_max else anchor
                        target_lo = anchor - 1 if anchor > self.score_min else anchor
                        if candidate.count(target_hi) >= candidate.count(target_lo):
                            candidate = [max(anchor, v) for v in candidate]
                        else:
                            candidate = [min(anchor, v) for v in candidate]
                vals = candidate
                if tuple(vals) not in recent_tail:
                    break

        self._recent_dim_tuples.append(tuple(vals))
        overall = max(self.score_min, min(self.score_max, int(sum(vals) / len(vals) + 0.5)))
        return overall, dict(zip(names, vals))

    def pick_delay(self) -> float:
        """Sample a natural mid-biased triangular delay strictly inside [delay_min, delay_max]."""
        if self.delay_min_sec == self.delay_max_sec:
            return self.delay_min_sec
        u1 = self._rng.uniform(self.delay_min_sec, self.delay_max_sec)
        u2 = self._rng.uniform(self.delay_min_sec, self.delay_max_sec)
        return (u1 + u2) / 2.0

    def pick_song_delay(
        self, *, is_first: bool = False, is_multi_dim: bool = False
    ) -> tuple[float, bool]:
        """Return `(seconds, is_long_pause)` simulating realistic listening cadence."""
        if self.delay_max_sec <= 0:
            return 0.0, False
        if is_first and not self.config.first_delay_enabled:
            return 0.0, False

        delay = self.pick_delay()
        if is_multi_dim and self.multi_dim_extra_delay_max_sec > 0:
            e1 = self._rng.uniform(self.multi_dim_extra_delay_min_sec, self.multi_dim_extra_delay_max_sec)
            e2 = self._rng.uniform(self.multi_dim_extra_delay_min_sec, self.multi_dim_extra_delay_max_sec)
            delay += (e1 + e2) / 2.0
        if not is_first and self.long_pause_prob > 0 and self._rng.random() < self.long_pause_prob:
            delay += self._rng.uniform(self.long_pause_min_sec, self.long_pause_max_sec)
            return delay, True
        return delay, False

    def pick_batch_transition_delay(self) -> float:
        """Return a short natural pause before fetching the next batch of extra works."""
        if self.delay_max_sec <= 0:
            return 0.0
        return self._rng.uniform(1.5, 3.5)

    def pick_startup_jitter(self) -> float:
        """Return a random startup jitter delay in seconds to avoid exact cron timing."""
        max_jitter = max(0.0, float(self.config.startup_jitter_max_sec))
        if max_jitter <= 0:
            return 0.0
        return self._rng.uniform(0.0, max_jitter)

    def maybe_shuffle_works(self, works: list[PartnerWork]) -> list[PartnerWork]:
        """Randomly shuffle pending works when `shuffle_works` is enabled."""
        if self.config.shuffle_works and len(works) > 1:
            return self._rng.sample(works, k=len(works))
        return list(works)

    def build_payload(self, work: PartnerWork) -> EvaluationDecision:
        """Build the submission decision for a single- or three-dimensional partner work."""
        use_multi = bool(self.config.enable_multi_dimension) and (
            work.is_multi_dimension
            or (self.multi_dim_prob > 0 and self._rng.random() < self.multi_dim_prob)
        )
        if use_multi:
            dim_defs = (
                work.dimensions
                if work.dimensions
                else [
                    {"id": "", "name": n, "code": c, "from_server": "false"}
                    for n, c in zip(self.multi_dimension_names, ("A", "B", "C", "D", "E"))
                ]
            )
            names = [d["name"] for d in dim_defs]
            overall, dim_map = self.pick_dimension_scores(names)
            dim_payload = [{**d, "score": dim_map[d["name"]]} for d in dim_defs]
            return EvaluationDecision(
                score=overall,
                tags=list(self.config.tags),
                custom_tags=list(self.config.custom_tags),
                comment=self.config.comment,
                sync_yun_circle=bool(self.config.sync_yun_circle),
                is_multi_dimension=True,
                dimension_scores=dim_map,
                dimension_payload=dim_payload,
            )

        return EvaluationDecision(
            score=self.pick_score(),
            tags=list(self.config.tags),
            custom_tags=list(self.config.custom_tags),
            comment=self.config.comment,
            sync_yun_circle=bool(self.config.sync_yun_circle),
        )
