"""Influx line protocol for focused overnight and workout insights."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from insight_series import _string
from physiology_insights import SleepWindow, associate_breathing, overnight_hrv, workout_patterns


def physiology_points(*, nights, samples, breathing, workouts, synced, hrv, rhr,
                      hr_coverage, as_of, timezone_name, tags, known_sports=frozenset()):
    zone = ZoneInfo(timezone_name)
    def timestamp(day):
        return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), zone).timestamp())
    lines = []
    current = {}
    current_breathing = {}
    for offset in reversed(range(31)):
        day = (date.fromisoformat(as_of) - timedelta(days=offset)).isoformat()
        night = nights.get(day)
        stats, breaths = {}, {}
        if night and night.start_s is not None and night.end_s is not None:
            window = SleepWindow(night.start_s, night.end_s)
            stats = overnight_hrv(window, samples)
            breaths = associate_breathing(window, breathing)
            if day == as_of:
                for t, value in samples:
                    if window.start <= t < window.end and 1 <= value <= 200:
                        lines.append(f'OvernightTrace,{tags} rmssd_ms={value:.4f} {int(t)}')
        fields = {key: stats.get(key, -1) for key in ('samples', 'sampled_pct', 'median_ms', 'q25_ms', 'q75_ms', 'half_change_ms')}
        fields.update({key: breaths.get(key, -999 if key == 'full_snr' else -1) for key in
                       ('full_brpm', 'deep_brpm', 'light_brpm', 'rem_brpm', 'full_sd', 'full_snr')})
        lines.append(f'OvernightSummary,{tags} ' + ','.join(f'{k}={v:.4f}' for k, v in fields.items()) + f' {timestamp(day)}')
        if day == as_of:
            current, current_breathing = stats, breaths
    if current.get('samples', 0):
        text = (f'Night ending {as_of}: median RMSSD {current["median_ms"]:.0f} ms from '
                f'{current["samples"]} samples; {current["sampled_pct"]:.0f}% of five-minute sleep slots sampled. ')
        if 'half_change_ms' in current:
            text += f'Second-half median {current["half_change_ms"]:+.0f} ms versus first half. '
        else:
            text += 'Too few samples for a first/second-half comparison. '
    else:
        text = f'No timestamped HRV samples matched to a main sleep ending {as_of}. '
    if current_breathing:
        text += f'Sleep breathing {current_breathing["full_brpm"]:.1f} breaths/min. Stage values are session summaries.'
    else:
        text += 'No unambiguous breathing summary matched within that sleep interval.'
    lines.append(f'OvernightRead,{tags} text={_string(text)} {timestamp(as_of)}')
    results = workout_patterns(workouts=workouts, outcomes={'hrv': hrv, 'rhr': rhr}, synced=synced,
                               hr_minutes=hr_coverage, as_of=as_of, known_sports=known_sports)
    for result in results:
        sport = result['sport'].replace('\\', '\\\\').replace(' ', '\\ ').replace(',', '\\,').replace('=', '\\=')
        delta = result['delta']
        unit = 'ms' if result['metric'] == 'hrv' else 'bpm'
        effect = f'{delta:+.1f} {unit}' if delta is not None else 'Not estimated'
        lines.append(f'WorkoutPattern,{tags},sport={sport},metric={result["metric"]},lag={result["lag"]} '
                     f'activity={_string(result["sport"].replace("_", " ").title())},'
                     f'vital={_string("HRV (RMSSD)" if result["metric"] == "hrv" else "Resting HR")},'
                     f'followup={_string("D+" + str(result["lag"]))},effect={_string(effect)},'
                     f'pairs={result["pairs"]},comparison_days={result["rest_days"]},'
                     f'delta={delta if delta is not None else -999:.4f},estimated={int(delta is not None)},'
                     f'read={_string(result["read"])} {timestamp(as_of)}')
    if not results:
        text = 'No logged workouts imported yet. Sync history to start building your workout recovery patterns.'
    else:
        sport_count = len({r['sport'] for r in results})
        estimates = sum(r['delta'] is not None and r['lag'] == 1 for r in results)
        activity_text = 'activity type' if sport_count == 1 else 'activity types'
        if estimates:
            text = (f'{sport_count} {activity_text} recorded; {estimates} next-morning comparisons available. '
                    'Differences compare your baseline-adjusted vitals with well-recorded days without logged workouts. '
                    'These are associations; other habits may explain them. Expand Workout follow-up for later mornings.')
        else:
            text = (f'Building your patterns: {sport_count} {activity_text} recorded. '
                    'More isolated workout days and well-recorded comparison days are needed. '
                    'Counts below show the current evidence. Expand Workout follow-up for later mornings and methods.')
    lines.append(f'WorkoutRead,{tags} text={_string(text)} {timestamp(as_of)}')
    return lines
