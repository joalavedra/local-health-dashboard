"""Overnight observations and exploratory workout associations, without DB access.

Workout windows inspired by NOOP ActivityCostEngine. Required Notice:
Copyright 2026 NoopApp. PolyForm Noncommercial 1.0.0; see NOTICE.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median, quantiles


@dataclass(frozen=True)
class SleepWindow:
    start: float
    end: float


@dataclass(frozen=True)
class Workout:
    identity: str
    sport: str
    start: datetime
    end: datetime


def overnight_hrv(window: SleepWindow, samples: list[tuple[float, float]]) -> dict[str, float]:
    # Deduplicate timestamps. Five-minute slots describe sampling, not sensor uptime.
    valid = sorted({t: v for t, v in samples if window.start <= t < window.end
                    and math.isfinite(v) and 1 <= v <= 200}.items())
    if not valid:
        return {'samples': 0, 'sampled_pct': 0}
    values = [v for _, v in valid]
    occupied = len({int((t - window.start) // 300) for t, _ in valid})
    expected = math.ceil((window.end - window.start) / 300)
    result = {'samples': len(valid), 'sampled_pct': min(100, 100 * occupied / expected),
              'median_ms': median(values)}
    if len(values) >= 4:
        q = quantiles(values, n=4, method='inclusive')
        result.update(q25_ms=q[0], q75_ms=q[2])
    midpoint = (window.start + window.end) / 2
    first = [v for t, v in valid if t < midpoint]
    second = [v for t, v in valid if t >= midpoint]
    # Require six samples in each half and at least half the expected slots in both.
    halves = [len({int((t - bound) // 300) for t, _ in valid if bound <= t < stop})
              for bound, stop in [(window.start, midpoint), (midpoint, window.end)]]
    if min(len(first), len(second)) >= 6 and min(halves) >= math.ceil(expected / 4):
        result['half_change_ms'] = median(second) - median(first)
    return result


def associate_breathing(window: SleepWindow, summaries: list[tuple[float, dict]]) -> dict:
    # The API gives a sample timestamp, not a session ID. Match only an unambiguous
    # summary within the sleep interval (including its end); never match by date alone.
    matches = {t: fields for t, fields in summaries if window.start <= t <= window.end}
    return next(iter(matches.values())) if len(matches) == 1 else {}


def _shift(day: str, offset: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=offset)).isoformat()


def _weeks(days) -> int:
    return len({date.fromisoformat(d).isocalendar()[:2] for d in days})


def workout_patterns(*, workouts: list[Workout], outcomes: dict[str, dict[str, float]],
                     synced: set[str], hr_minutes: dict[str, float], as_of: str,
                     known_sports: set[str] = frozenset()) -> list[dict]:
    """D+1..3 against prior-baseline-adjusted, no-logged-workout observations.

    Local END date anchors a workout crossing midnight. Multiple sports on one day
    are excluded. Censor follow-up at another workout and exclude recent exercise
    (prior three dates); never count a repeated workout as independent recovery.
    Sync completeness and >=16 h HR are required to label a comparison date.
    No causal effect, recovery time, or composite recovery score is estimated.
    """
    start = _shift(as_of, -89)
    by_day: dict[str, set[str]] = {}
    span_owners: dict[str, set[str]] = {}
    seen = set()
    for w in workouts:
        if w.identity in seen:
            continue
        seen.add(w.identity)
        day = w.end.date().isoformat()
        by_day.setdefault(day, set()).add(w.sport)
        for offset in range((w.end.date() - w.start.date()).days + 1):
            span = _shift(w.start.date().isoformat(), offset)
            span_owners.setdefault(span, set()).add(day)
    sports = known_sports | {s for d, ss in by_day.items() if start <= d <= as_of for s in ss}
    results = []
    for metric, values in outcomes.items():
        residuals = {}
        for day, value in values.items():
            if not start <= day <= as_of or not math.isfinite(value) or value <= 0:
                continue
            prior = [values.get(_shift(day, -i)) for i in range(1, 15)]
            prior = [v for v in prior if v is not None and math.isfinite(v) and v > 0]
            if len(prior) >= 7:
                residuals[day] = value - median(prior)
        rest = [d for d in residuals
                if all(_shift(d, -i) in synced and _shift(d, -i) not in span_owners
                       and hr_minutes.get(_shift(d, -i), 0) >= 960 for i in range(4))]
        baseline = median([residuals[d] for d in rest]) if rest else None
        for sport in sorted(sports):
            sessions = [d for d, ss in by_day.items() if start <= d < as_of and ss == {sport}]
            for lag in (1, 2, 3):
                pairs = []
                for day in sessions:
                    follow = _shift(day, lag)
                    window = [_shift(day, i) for i in range(-3, lag + 1)]
                    if (follow in residuals and all(d in synced for d in window)
                            and all(span_owners.get(d, set()) <= {day} for d in window)
                            and all(hr_minutes.get(_shift(day, -i), 0) >= 960 for i in range(1, 4))):
                        pairs.append((day, residuals[follow]))
                enough = len(pairs) >= 5 and _weeks(d for d, _ in pairs) >= 3 and len(rest) >= 7 and _weeks(rest) >= 3
                delta = median([v for _, v in pairs]) - baseline if enough else None
                results.append({'sport': sport, 'metric': metric, 'lag': lag, 'sessions': len(sessions),
                                'pairs': len(pairs), 'rest_days': len(rest), 'delta': delta,
                                'read': ('Exploratory association; other habits may explain the difference.' if enough else
                                         'Building: needs 5 isolated workout days across 3 weeks and 7 comparison days across 3 weeks.')})
    return results
