"""Pure Google Health v4 adapters. Times are UTC; fields retain explicit units."""
from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime, timezone


def number(value, *, minimum=0, maximum=math.inf):
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) and minimum <= result <= maximum else None


def instant(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        # Python 3.10 accepts three or six fractional digits; RFC3339/Influx may use any.
        value = re.sub(r'\.(\d+)(?=Z$|[+-]\d{2}:\d{2}$)',
                       lambda match: '.' + match[1][:6].ljust(6, '0'), value)
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return result.astimezone(timezone.utc) if result.tzinfo else None


def duration(value):
    return number(value[:-1]) if isinstance(value, str) and value.endswith('s') else None


def source_tags(point, device):
    # Keep provider provenance as fields on the record, never infer a device identity.
    return {'Device': device, 'provider': 'google'}


def physiology_record(point: dict, device: str) -> dict | None:
    if 'heartRateVariability' in point:
        payload = point['heartRateVariability']
        measurement = 'HRV Samples'
        candidates = {
            'rmssd_ms': number(payload.get('rootMeanSquareOfSuccessiveDifferencesMilliseconds'), minimum=1, maximum=200),
            'sdnn_ms': number(payload.get('standardDeviationMilliseconds'), minimum=0),
            'lf_power': number((payload.get('metadata') or {}).get('lowFrequencyPower')),
            'hf_power': number((payload.get('metadata') or {}).get('highFrequencyPower')),
        }
        if candidates['rmssd_ms'] is None and candidates['sdnn_ms'] is None:
            return None
    elif 'respiratoryRateSleepSummary' in point:
        payload = point['respiratoryRateSleepSummary']
        measurement = 'Sleep Breathing'
        candidates = {}
        for stage, key in [('full', 'fullSleepStats'), ('deep', 'deepSleepStats'),
                           ('light', 'lightSleepStats'), ('rem', 'remSleepStats')]:
            stats = payload.get(key) or {}
            candidates[stage + '_brpm'] = number(stats.get('breathsPerMinute'), minimum=1, maximum=100)
            candidates[stage + '_sd'] = number(stats.get('standardDeviation'))
            candidates[stage + '_snr'] = number(stats.get('signalToNoise'), minimum=-math.inf)
        if candidates['full_brpm'] is None:
            return None
    else:
        return None
    timestamp = instant((payload.get('sampleTime') or {}).get('physicalTime'))
    if timestamp is None:
        return None
    # Influx merges fields at the same timestamp; explicit missing values clear corrections.
    fields = {k: v if v is not None else -999.0 for k, v in candidates.items()}
    fields['source_id'] = str(point.get('name') or '')
    return {'measurement': measurement, 'tags': source_tags(point, device),
            'time': timestamp.isoformat(), 'fields': fields}


def workout_record(point: dict, device: str) -> dict | None:
    payload = point.get('exercise') or {}
    interval = payload.get('interval') or {}
    start, end = instant(interval.get('startTime')), instant(interval.get('endTime'))
    if start is None or end is None or not 0 < (end - start).total_seconds() <= 86400:
        return None
    sport = payload.get('exerciseType') or 'UNKNOWN'
    identity = str(point.get('name') or f'{start.isoformat()}/{end.isoformat()}/{sport}')
    metrics = payload.get('metricsSummary') or {}
    fields = {'end_s': end.timestamp(), 'duration_s': (end - start).total_seconds(),
              'source_id': str(point.get('name') or ''), 'display_name': str(payload.get('displayName') or sport)}
    candidates = {'active_duration_s': duration(payload.get('activeDuration')),
                  'average_hr_bpm': number(metrics.get('averageHeartRateBeatsPerMinute'), minimum=20, maximum=250),
                  'calories_kcal': number(metrics.get('caloriesKcal')),
                  'distance_m': number(metrics.get('distanceMillimeters')),
                  'steps': number(metrics.get('steps'))}
    if candidates['distance_m'] is not None:
        candidates['distance_m'] /= 1000
    if candidates['active_duration_s'] is not None and candidates['active_duration_s'] > fields['duration_s']:
        candidates['active_duration_s'] = None
    fields.update({k: v for k, v in candidates.items() if v is not None})
    return {'measurement': 'Workouts', 'time': start.isoformat(),
            'tags': {**source_tags(point, device), 'sport': sport,
                     'workout_id': hashlib.sha256(identity.encode()).hexdigest()[:24]}, 'fields': fields}
