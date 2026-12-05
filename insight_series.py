"""Build InfluxDB series for the sleep and personal-pattern dashboard panels."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from health_insights import (PATTERN_WINDOW_DAYS, SleepNight, personal_pattern,
                             schedule_variation, sleep_components)

SLEEP_FIELDS = ('duration_pct', 'efficiency_pct', 'deep_min', 'rem_min', 'restorative_pct')
PATTERNS = (
    ('sleep_hrv', 'Sleep → waking HRV', 'sleep', 'hrv', 0, 'ms per hour of sleep', 0.5),
    ('sleep_rhr', 'Sleep → wake-date resting HR', 'sleep', 'rhr', 0, 'bpm per hour of sleep', 0.5),
    ('strain_hrv', 'Strain → next-day HRV', 'strain', 'hrv', 1, 'ms per strain point', 2.0),
    ('strain_rhr', 'Strain → next-day resting HR', 'strain', 'rhr', 1, 'bpm per strain point', 2.0),
)


def _string(value: str) -> str:
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ') + '"'


def insight_points(*, days: list[str], nights: dict[str, SleepNight], hrv: dict[str, float],
                   rhr: dict[str, float], strains: dict[str, float], hr_coverage: dict[str, float],
                   need_min: float, timezone_name: str, tags: str) -> list[str]:
    if not days:
        return []
    zone = ZoneInfo(timezone_name)

    def timestamp(day: str) -> int:
        return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), zone).timestamp())

    lines = []
    for day in days:
        window_start = (date.fromisoformat(day) - timedelta(days=13)).isoformat()
        recent = [n for d, n in sorted(nights.items()) if window_start <= d <= day]
        schedule = schedule_variation(recent)
        night = nights.get(day)
        components = sleep_components(night, need_min) if night else {}
        values = {key: components.get(key, -1) for key in SLEEP_FIELDS}
        values.update(bedtime_sd_min=schedule.bedtime_sd_min if schedule.bedtime_sd_min is not None else -1,
                      wake_sd_min=schedule.wake_sd_min if schedule.wake_sd_min is not None else -1,
                      schedule_nights=schedule.nights)
        fields = ','.join(f'{key}={value:.3f}' for key, value in values.items())
        lines.append(f'SleepBreakdown,{tags} {fields} {timestamp(day)}')
        if day == days[-1]:
            if night:
                text = (f'Sleep ending {day}: {night.asleep_min / 60:.1f} h asleep against your '
                        f'{need_min / 60:.1f} h target. Efficiency {components["efficiency_pct"]:.0f}%. ')
                if 'restorative_pct' in components:
                    text += (f'Device-estimated deep + REM: {components["restorative_pct"]:.0f}% of sleep. '
                             'Stages are estimates, not a measure of how restored you are. ')
                else:
                    text += 'Deep/REM breakdown unavailable or incomplete. '
            else:
                text = f'No main sleep recorded for {day}. '
            if schedule.bedtime_sd_min is not None and schedule.wake_sd_min is not None:
                text += (f'Across {schedule.nights}/14 recorded nights, bedtime varied by '
                         f'{schedule.bedtime_sd_min:.0f} min and wake time by {schedule.wake_sd_min:.0f} min '
                         '(clock-time standard deviation).')
            else:
                text += (f'Schedule variability needs 7 nights and a stable clock-time center; '
                         f'{schedule.nights}/14 nights recorded.')
            lines.append(f'SleepRead,{tags} text={_string(text)} {timestamp(day)}')

    sleep_hours = {d: n.asleep_min / 60 for d, n in nights.items()}
    for key, label, predictor, outcome, lag, unit, spread in PATTERNS:
        result = personal_pattern(predictor=sleep_hours if predictor == 'sleep' else strains,
                                  outcome=hrv if outcome == 'hrv' else rhr, as_of=days[-1],
                                  lag_days=lag, min_predictor_iqr=spread,
                                  hr_minutes=hr_coverage if predictor == 'strain' else None)
        estimate = result.estimate
        effect = f'{estimate.slope:+.2f} {unit}' if estimate else 'Not estimated'
        interval = f'{estimate.lo:+.2f} to {estimate.hi:+.2f}' if estimate else 'Not estimated'
        fields = (f'pattern={_string(label)},paired_days={len(result.pairs)},weeks={result.weeks},'
                  f'effect={_string(effect)},interval={_string(interval)},'
                  f'read={_string(result.explanation)},estimated={int(estimate is not None)}')
        fields += (f',slope={estimate.slope if estimate else -999:.6f},'
                   f'lo={estimate.lo if estimate else -999:.6f},'
                   f'hi={estimate.hi if estimate else -999:.6f},r={estimate.r if estimate else -999:.6f}')
        # All rows are emitted, including withheld results, so an old estimate never fills a gap.
        lines.append(f'PersonalPattern,{tags},relationship={key} {fields} {timestamp(days[-1])}')
        by_day = {pair.day: pair for pair in result.pairs}
        end = date.fromisoformat(days[-1])
        for offset in range(PATTERN_WINDOW_DAYS):
            day = (end - timedelta(days=offset)).isoformat()
            pair = by_day.get(day)
            # Clear former pairs when a corrected input no longer qualifies.
            lines.append(f'PersonalPatternPair,{tags},relationship={key} '
                         f'predictor={pair.predictor if pair else -999:.4f},'
                         f'outcome_delta={pair.outcome_delta if pair else -999:.4f},'
                         f'eligible={int(pair is not None)} {timestamp(day)}')
    return lines
