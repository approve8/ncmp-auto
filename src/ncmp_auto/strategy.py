"""Configurable scoring, anti-streak, shuffling, and human-like pacing strategy."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .api import PartnerWork
from .config import StrategyConfig


@dataclass
class EvaluationDecision:
    score: int
    tags: list[str] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)
    comment: str = ""
    sync_yun_circle: bool = False


class RatingStrategy:
    """Chooses rating scores (with anti-streak protection), order, and multimodal delays."""

    def __init__(self, config: StrategyConfig, rng: random.Random | None = None) -> None:
        self.config = config
        self._rng = rng or random.Random()
        self._recent_scores: list[int] = []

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

    def pick_delay(self) -> float:
        """Sample a natural mid-biased triangular delay strictly inside [delay_min, delay_max]."""
        if self.delay_min_sec == self.delay_max_sec:
            return self.delay_min_sec
        u1 = self._rng.uniform(self.delay_min_sec, self.delay_max_sec)
        u2 = self._rng.uniform(self.delay_min_sec, self.delay_max_sec)
        return (u1 + u2) / 2.0

    def pick_song_delay(self, *, is_first: bool = False) -> tuple[float, bool]:
        """Return `(seconds, is_long_pause)` simulating realistic listening cadence."""
        if self.delay_max_sec <= 0:
            return 0.0, False
        if is_first and not self.config.first_delay_enabled:
            return 0.0, False

        delay = self.pick_delay()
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

    def build_payload(self, work: PartnerWork) -> EvaluationDecision:  # noqa: ARG002
        """Build the submission decision for a given partner work."""
        return EvaluationDecision(
            score=self.pick_score(),
            tags=list(self.config.tags),
            custom_tags=list(self.config.custom_tags),
            comment=self.config.comment,
            sync_yun_circle=bool(self.config.sync_yun_circle),
        )
