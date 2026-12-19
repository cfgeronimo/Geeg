"""The paired bootstrap of `docs/HARNESS_PLAN.md`, section 13.

A candidate configuration and the baseline are run on the same scenarios with the same seeds.
Each pair gives one difference (candidate minus baseline). The effect is the mean difference; its
interval comes from 2,000 resamples of the pairs, with replacement, at 95 percent, by the
percentile method (linear interpolation between the two nearest resampled means). Every resample
draws from `random.Random(seed)`, so the same data and seed give the same interval.

A change whose interval includes zero is rejected.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence

RESAMPLES = 2_000
CONFIDENCE = 0.95


@dataclass(frozen=True)
class Interval:
    effect: float
    low: float
    high: float
    pairs: int
    resamples: int
    confidence: float

    def to_dict(self) -> dict[str, float | int]:
        return {"effect": self.effect, "low": self.low, "high": self.high, "pairs": self.pairs,
                "resamples": self.resamples, "confidence": self.confidence}


def _quantile(sorted_values: Sequence[float], fraction: float) -> float:
    position = (len(sorted_values) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def paired_bootstrap(baseline: Sequence[float], candidate: Sequence[float], *, resamples: int = RESAMPLES,
                     confidence: float = CONFIDENCE, seed: int = 0) -> Interval:
    """The mean of candidate minus baseline over pairs, and its bootstrap interval."""
    if len(baseline) != len(candidate):
        raise ValueError("a paired comparison needs as many candidate values as baseline values")
    if not baseline:
        raise ValueError("a paired comparison needs at least one pair")
    if not 0 < confidence < 1:
        raise ValueError("the confidence is a fraction between 0 and 1")
    differences = [float(c) - float(b) for b, c in zip(baseline, candidate)]
    count = len(differences)
    effect = sum(differences) / count
    rng = random.Random(seed)
    means = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(count):
            total += differences[rng.randrange(count)]
        means.append(total / count)
    means.sort()
    tail = (1 - confidence) / 2
    return Interval(effect, _quantile(means, tail), _quantile(means, 1 - tail), count, resamples, confidence)


def includes_zero(interval: Interval) -> bool:
    """True when the interval does not rule out no effect."""
    return interval.low <= 0.0 <= interval.high
