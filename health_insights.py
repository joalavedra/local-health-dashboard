"""Sleep components and exploratory personal associations.

Inspired by NOOP StrandAnalytics. Required Notice: Copyright 2026 NoopApp
License: https://polyformproject.org/licenses/noncommercial/1.0.0
See NOTICE and docs/metrics.md for source and local adaptations.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median, quantiles

SCHEDULE_MIN_NIGHTS = 7
PATTERN_WINDOW_DAYS = 90
PATTERN_MIN_PAIRS = 30
PATTERN_MIN_WEEKS = 6
PATTERN_BASELINE_DAYS = 14
PATTERN_BASELINE_MIN_NIGHTS = 7
PATTERN_HR_MINUTES = 16 * 60
BOOTSTRAP_REPEATS = 1000


@dataclass(frozen=True)
class SleepNight:
    asleep_min: float
    inbed_min: float
    bedtime_h: float
    wake_h: float
    deep_min: float | None
    rem_min: float | None
    start_s: float | None = None
    end_s: float | None = None


@dataclass(frozen=True)
class ScheduleVariation:
    nights: int
    bedtime_sd_min: float | None
    wake_sd_min: float | None


def circular_sd_minutes(hours: list[float]) -> float | None:
    """Clock-time SD with midnight wrapping. No stable center gives no estimate."""
    if len(hours) < SCHEDULE_MIN_NIGHTS:
        return None
    angles = [h * math.tau / 24 for h in hours]
    resultant = math.hypot(sum(math.cos(a) for a in angles),
                            sum(math.sin(a) for a in angles)) / len(hours)
    if resultant < 1e-6:
        return None
    if resultant >= 1 - 1e-15:
        return 0.0
    return math.sqrt(-2 * math.log(min(1.0, resultant))) * 24 / math.tau * 60


def schedule_variation(nights: list[SleepNight]) -> ScheduleVariation:
    return ScheduleVariation(len(nights),
                             circular_sd_minutes([n.bedtime_h for n in nights]),
                             circular_sd_minutes([n.wake_h for n in nights]))


def sleep_components(night: SleepNight, need_min: float) -> dict[str, float]:
    fields = {
        'duration_pct': min(100.0, night.asleep_min / need_min * 100),
        'efficiency_pct': night.asleep_min / night.inbed_min * 100,
    }
    if night.deep_min is not None:
        fields['deep_min'] = night.deep_min
    if night.rem_min is not None:
        fields['rem_min'] = night.rem_min
    if night.deep_min is not None and night.rem_min is not None:
        fields['restorative_pct'] = min(100.0, (night.deep_min + night.rem_min) / night.asleep_min * 100)
    return fields


@dataclass(frozen=True)
class PatternPair:
    day: str
    predictor: float
    outcome_delta: float


@dataclass(frozen=True)
class PatternEstimate:
    r: float
    slope: float
    lo: float
    hi: float


@dataclass(frozen=True)
class PersonalPattern:
    pairs: tuple[PatternPair, ...]
    weeks: int
    estimate: PatternEstimate | None
    explanation: str


def _fit(pairs: list[PatternPair] | tuple[PatternPair, ...]) -> tuple[float, float] | None:
    n = len(pairs)
    if n < 3:
        return None
    xmean = math.fsum(p.predictor for p in pairs) / n
    ymean = math.fsum(p.outcome_delta for p in pairs) / n
    xx = math.fsum((p.predictor - xmean) ** 2 for p in pairs)
    yy = math.fsum((p.outcome_delta - ymean) ** 2 for p in pairs)
    xy = math.fsum((p.predictor - xmean) * (p.outcome_delta - ymean) for p in pairs)
    if xx <= 1e-12 or yy <= 1e-12:
        return None
    return max(-1.0, min(1.0, xy / math.sqrt(xx * yy))), xy / xx


def personal_pattern(*, predictor: dict[str, float], outcome: dict[str, float],
                     as_of: str, lag_days: int, min_predictor_iqr: float,
                     hr_minutes: dict[str, float] | None = None) -> PersonalPattern:
    """Fixed relationship and lag; baseline-adjusted outcome; weekly block bootstrap.

    Sleep is indexed by wake date (lag 0). Prior-day strain uses lag 1. Only
    observed, exactly aligned calendar dates count. No recovery-score inputs or
    outcome imputation. This estimates associations, never a causal effect.
    """
    end = date.fromisoformat(as_of)
    start = end - timedelta(days=PATTERN_WINDOW_DAYS - 1)
    pairs = []
    for day, y in sorted(outcome.items()):
        current = date.fromisoformat(day)
        if not start <= current <= end or not math.isfinite(y):
            continue
        source = (current - timedelta(days=lag_days)).isoformat()
        x = predictor.get(source)
        if x is None or not math.isfinite(x):
            continue
        if hr_minutes is not None and hr_minutes.get(source, 0) < PATTERN_HR_MINUTES:
            continue
        prior = [outcome.get((current - timedelta(days=i)).isoformat())
                 for i in range(1, PATTERN_BASELINE_DAYS + 1)]
        valid = [v for v in prior if v is not None and math.isfinite(v)]
        if len(valid) < PATTERN_BASELINE_MIN_NIGHTS:
            continue
        pairs.append(PatternPair(day, x, y - median(valid)))

    blocks: dict[tuple[int, int], list[PatternPair]] = defaultdict(list)
    for p in pairs:
        iso = date.fromisoformat(p.day).isocalendar()
        blocks[(iso[0], iso[1])].append(p)
    n, weeks = len(pairs), len(blocks)

    def withheld(reason: str) -> PersonalPattern:
        return PersonalPattern(tuple(pairs), weeks, None, reason)

    if n < PATTERN_MIN_PAIRS or weeks < PATTERN_MIN_WEEKS:
        return withheld(f'Building history: {n}/{PATTERN_MIN_PAIRS} days; '
                        f'{weeks}/{PATTERN_MIN_WEEKS} weeks.')
    q1, _, q3 = quantiles([p.predictor for p in pairs], n=4, method='inclusive')
    if q3 - q1 < min_predictor_iqr:
        return withheld('Not enough variation in recorded sleep or strain to compare reliably.')
    fitted = _fit(pairs)
    if fitted is None:
        return withheld('Not enough variation in the paired readings to estimate a relationship.')

    rng = random.Random(0)
    week_blocks = list(blocks.values())
    slopes = []
    for _ in range(BOOTSTRAP_REPEATS):
        sample = [p for block in rng.choices(week_blocks, k=weeks) for p in block]
        result = _fit(sample)
        if result is not None:
            slopes.append(result[1])
    if len(slopes) < BOOTSTRAP_REPEATS * 0.9:
        return withheld('Too few varied week samples to estimate uncertainty.')
    slopes.sort()
    lo, hi = slopes[int(len(slopes) * 0.025)], slopes[math.ceil(len(slopes) * 0.975) - 1]
    explanation = ('Range includes zero; direction is uncertain.' if lo <= 0 <= hi else
                   'Exploratory; other factors may explain it.')
    return PersonalPattern(tuple(pairs), weeks, PatternEstimate(fitted[0], fitted[1], lo, hi), explanation)
