#!/usr/bin/env python3
"""Compute NOOP-style scores from the Fitbit/Google Health data already in
InfluxDB and write them back as new measurements.

Adapted from NOOP's StrandAnalytics (recovered at github.com/ParthJadhav/noop; PolyForm
Noncommercial 1.0.0). Required Notice: Copyright 2026 NoopApp.
License terms: https://polyformproject.org/licenses/noncommercial/1.0.0
See NOTICE and docs/metrics.md for source revision and local differences.
These derived algorithms are for noncommercial use only:
- Recovery (0-100, RecoveryScorer): HRV vs personal baseline (60%), resting HR
  (20%), sleep duration / configured need (15%), respiration (5%), squashed through a
  logistic. Cold-starts (no score) until 4 prior baseline nights.
- Strain (0-21, StrainScorer): Edwards TRIMP over the day's intraday heart rate.
- IllnessScore (0-100, IllnessSignalEngine): multi-signal heads-up — RHR up,
  HRV down, respiration up, skin temp up vs personal baselines; >=2 signals
  must corroborate. level: -1 unavailable, 0 quiet, 1 mild (>=25), 2 raised (>=50). NOOP's
  journal-based confounder suppression (alcohol/travel/...) has no data source
  here and is omitted — expect occasional false raises after a night out.
- VitalBand (VitalBands): personal in-range band per vital, |z| <= 2 vs the
  trailing baseline once it is trusted (>=14 nights); no band before that
  (NOOP falls back to population ranges — omitted here).
- SleepDebt (SleepDebt): rolling 14-night ledger of (slept - need) minutes,
  need = SLEEP_NEED_HOURS (default 8 h). Nights without data are skipped, never zero-filled.

Standard library only. Reads/writes InfluxDB 1.x over HTTP.
"""

from __future__ import annotations

import json
import math
import os
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from health_insights import SleepNight
from google_health_records import instant
from insight_series import insight_points
from physiology_insights import Workout
from physiology_series import physiology_points

INFLUX = os.environ.get("INFLUX_URL") or "http://localhost:8086"
DB = "FitbitHealthStats"
DEVICE = os.environ.get("DEVICENAME") or "Fitbit_Air"
METRIC_MODEL = "2"
DERIVED_MEASUREMENTS = {"Recovery", "Strain", "IllnessScore", "VitalBand", "SleepDebt",
                        "FitnessAge", "RecoveryForecast", "Vitality", "Circadian",
                        "RecoveryDriver", "VitalityDriver", "Insight", "MetricQuality", "DailyStatus",
                        "SleepBreakdown", "SleepRead", "PersonalPattern", "PersonalPatternPair",
                        "OvernightSummary", "OvernightRead", "OvernightTrace", "WorkoutPattern", "WorkoutRead"}

# Recovery weights / logistic (recovery.py)
W_HRV, W_RHR, W_RESP, W_SLEEP = 0.60, 0.20, 0.05, 0.15
LOGISTIC_K, LOGISTIC_Z0 = 1.6, -0.20
SLEEP_CENTER, SLEEP_SCALE = 0.85, 0.12
MIN_NIGHTS_SEED = 4
# Strain (StrainScorer)
MAX_STRAIN, STRAIN_DENOM = 21.0, 7201.0
MIN_HR_COVERAGE_MIN = 60.0
EDWARDS = [(90, 5), (80, 4), (70, 3), (60, 2), (50, 1)]
# Illness heads-up thresholds inherited from the original NOOP adaptation.
ILLNESS_Z_FIRE, ILLNESS_K, ILLNESS_CAP = 2.0, 22.0, 40.0
ILLNESS_MILD, ILLNESS_RAISE, ILLNESS_MIN_SIGNALS = 25.0, 50.0, 2
MIN_NIGHTS_TRUST = 14
SKIN_SPREAD_C = 0.3  # degC minimum baseline SD for skin temperature deviation
# Vital bands (VitalBands.sigmaK): in-range is |z| <= 2 vs the personal baseline
BAND_SIGMA_K = 2.0
BAND_FLOORS = {"resting_hr": 2.0, "hrv": 5.0, "resp_rate": 0.5, "skin_temp_dev": 0.3}
# Sleep debt (SleepDebt): 14-night ledger vs an 8 h need
SLEEP_DEBT_WINDOW = 14
SLEEP_NEED_MIN = float(os.environ.get("SLEEP_NEED_HOURS") or 8) * 60.0
if not 240 <= SLEEP_NEED_MIN <= 720:
    raise ValueError("SLEEP_NEED_HOURS must be between 4 and 12")
# Fitness age (FitnessAgeEngine — Nes 2011 HUNT model inverted self-consistently;
# the waist/body term cancels, so only age, sex, resting HR and activity matter).
# A fitness comparison vs an average peer, never a "biological age" claim.
FA_COEFFS = {"male": (0.296, 0.155, 0.226), "female": (0.247, 0.114, 0.198)}  # ageC, rhrC, paiC
FA_RHR_REF, FA_PAI_REF = 65.0, 5.0
FA_MIN_AGE, FA_MAX_AGE = 20.0, 80.0
FA_MIN_RHR_DAYS = 4  # of the last 7 nights
STRAIN_TO_100 = 100.0 / MAX_STRAIN  # our Strain is 0-21; NOOP v8 Effort is 0-100
USER_AGE = float(os.environ.get("USER_AGE") or 30)
USER_SEX = (os.environ.get("USER_SEX") or "male").lower()
if not 18 <= USER_AGE <= 100 or USER_SEX not in FA_COEFFS:
    raise ValueError("USER_AGE must be 18–100 and USER_SEX must be male or female")
DEFAULT_MAX_HR = float(os.environ.get("MAX_HEART_RATE") or (208 - 0.7 * USER_AGE))
if not 100 <= DEFAULT_MAX_HR <= 240:
    raise ValueError("MAX_HEART_RATE must be between 100 and 240")
# Vitality / Body Age (VitalityEngine — WHOOP-Age method): per-factor published
# all-cause-mortality hazard ratios vs a population reference, log-hazards summed
# with an overlap shrink, converted to years via the Gompertz doubling time
# (~8 y). A wellness comparison, never a clinical biological age.
VIT_LN_PER_YEAR = math.log(2) / 8.0
VIT_SHRINK, VIT_MIN_FACTORS = 0.75, 3
VIT_MIN_AGE, VIT_MAX_AGE, VIT_PER_YEAR = 20.0, 90.0, 2.5
VIT_RMSSD_NORM = [(20, 47), (30, 40), (40, 33), (50, 29), (60, 25), (70, 22), (80, 20)]
# Body clock (CircadianEngine): single-component cosinor (Halberg) over the
# rest-activity rhythm; acrophase → estimated temperature-minimum → offset vs
# the user's own sleep schedule. Light/sleep TIMING advice only, never a
# supplement. Hours must be LOCAL — set LOCAL_TZ (IANA name) in .env.
CIRC_MIN_DAYS, CIRC_GOOD_DAYS = 7, 14
CIRC_MIN_REL_AMP = 0.10
CIRC_SHIFT_PER_DAY = 1.0          # hours/day re-entrainment rate
CIRC_CBT_BEFORE_WAKE = 2.5        # CBTmin sits ~2.5 h before habitual wake
CIRC_ACRO_AFTER_CBT = 12.0        # activity peak ~12 h after CBTmin
LOCAL_TZ = os.environ.get("LOCAL_TZ") or "UTC"
# Recovery forecast (RecoveryForecaster): tomorrow-morning recovery estimate
FC_WINDOW, FC_MIN_NIGHTS, FC_TRUSTED_NIGHTS = 14, 5, 10
FC_STRAIN_W, FC_EFFORT_SPREAD, FC_STRAIN_CAP = 9.0, 12.0, 12.0
FC_SLEEP_W, FC_SLEEP_OVER_CAP = 14.0, 0.25
FC_REVERSION_W, FC_REVERSION_CAP = 1.0, 8.0
FC_MIN_BAND, FC_THIN_BAND = 8.0, 6.0


# --------------------------------------------------------------------------- #
# InfluxDB I/O
# --------------------------------------------------------------------------- #
def influx_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def read_query(measurement: str, fields: str, condition: str = "", suffix: str = "") -> str:
    predicate = f"\"Device\" = '{influx_literal(DEVICE)}'"
    if measurement in DERIVED_MEASUREMENTS:
        predicate += f" AND \"model\" = '{METRIC_MODEL}'"
    if condition:
        predicate += " AND " + condition
    return f'SELECT {fields} FROM "{measurement}" WHERE {predicate} {suffix}'


def query(q: str) -> list[dict]:
    url = f"{INFLUX}/query?" + urllib.parse.urlencode({"db": DB, "q": q})
    with urllib.request.urlopen(url, timeout=30) as r:
        payload = json.load(r)
    if "error" in payload:
        raise RuntimeError(f"InfluxDB query failed: {payload['error']}")
    results = payload.get("results", [])
    if not results:
        raise RuntimeError("InfluxDB returned no query result")
    for result in results:
        if "error" in result:
            raise RuntimeError(f"InfluxDB query failed: {result['error']}")
    return results[0].get("series", [])


def local_time(ts: str) -> datetime:
    parsed = instant(ts)
    if parsed is None:
        raise ValueError("Invalid RFC3339 timestamp from InfluxDB")
    return parsed.astimezone(ZoneInfo(LOCAL_TZ))


def calendar_days(day: str, count: int, *, exclude_today: bool = False) -> list[str]:
    end = date.fromisoformat(day) - timedelta(days=int(exclude_today))
    return [(end - timedelta(days=i)).isoformat() for i in reversed(range(count))]


def daily(measurement: str, field: str) -> dict[str, float]:
    """Latest finite value per local day, for the configured device only."""
    rows = query(read_query(measurement, f'"{field}"', suffix="ORDER BY time ASC"))
    out: dict[str, float] = {}
    for s in rows:
        for ts, val in s["values"]:
            if val is not None and math.isfinite(float(val)):
                value = float(val)
                if measurement in {"HRV", "RestingHR", "BreathingRate", "VO2Max"} and value <= 0:
                    continue
                if measurement == "Total Steps" and value < 0:
                    continue
                out[local_time(ts).date().isoformat()] = value
    return out


def sleep_by_day() -> dict[str, SleepNight]:
    """One validated main sleep per local wake date, preserving unknown stages."""
    rows = query(read_query("Sleep Summary", '"minutesAsleep", "minutesInBed", "minutesDeep", "minutesREM", "hasDetailedStages", "end_s"',
                            "\"isMainSleep\" = 'True'", "ORDER BY time ASC"))
    sessions: dict[str, SleepNight] = {}
    for series in rows:
        for row in series["values"]:
            values = dict(zip(series["columns"], row))
            asleep, inbed = values.get("minutesAsleep"), values.get("minutesInBed")
            if asleep is None or inbed is None:
                continue
            asleep, inbed = float(asleep), float(inbed)
            if not (0 < asleep <= inbed <= 1440):
                continue
            stages = []
            for field in ("minutesDeep", "minutesREM"):
                value = values.get(field)
                stages.append(float(value) if value is not None and 0 <= float(value) <= asleep else None)
            deep, rem = stages
            if deep is not None and rem is not None and deep + rem > asleep + 2:
                deep = rem = None
            detailed = values.get("hasDetailedStages")
            if detailed is False or (detailed is None and deep == 0 and rem == 0):
                deep = rem = None
            start = local_time(values["time"])
            end_s = values.get("end_s") or start.timestamp() + inbed * 60
            if not start.timestamp() < end_s <= start.timestamp() + 86400:
                continue
            end = datetime.fromtimestamp(end_s, ZoneInfo(LOCAL_TZ))
            day = end.date().isoformat()
            if day not in sessions or inbed > sessions[day].inbed_min:
                sessions[day] = SleepNight(asleep, inbed, start.hour + start.minute / 60,
                                           end.hour + end.minute / 60, deep, rem, start.timestamp(), end.timestamp())
    return sessions


def records(measurement: str, fields: str, suffix="") -> list[dict]:
    rows = query(read_query(measurement, fields, "time > now() - 120d", suffix))
    return [{**series.get("tags", {}), **dict(zip(series["columns"], row))}
            for series in rows for row in series["values"]]


def physiology_inputs():
    samples = [(local_time(r["time"]).timestamp(), float(r["rmssd_ms"]))
               for r in records("HRV Samples", '"rmssd_ms"') if r.get("rmssd_ms") is not None]
    breathing = [(local_time(r["time"]).timestamp(), {k: v for k, v in r.items()
                  if k not in {"time"} and isinstance(v, (int, float)) and math.isfinite(v) and v != -999})
                 for r in records("Sleep Breathing", '*') if r.get("full_brpm", -1) > 0]
    syncs = {local_time(r["time"]).date().isoformat(): r
             for r in records("ExerciseSync", '"complete", "batch_s"')}
    synced = {d for d, r in syncs.items() if r.get("complete") == 1}
    workouts = []
    for r in records("Workouts", '"end_s", "batch_s"', 'GROUP BY "sport", "workout_id"'):
        start = local_time(r["time"])
        day = start.date().isoformat()
        # A re-fetch replaces the set, including deletions/corrections from Google.
        if (r.get("end_s") is not None and r.get("batch_s") == syncs.get(day, {}).get("batch_s")
                and r.get("sport") and r.get("workout_id")):
            workouts.append(Workout(r["workout_id"], r["sport"], start,
                                    datetime.fromtimestamp(r["end_s"], ZoneInfo(LOCAL_TZ))))
    previous_sports = {r["sport"] for r in records("WorkoutPattern", '"estimated"', 'GROUP BY "sport"')}
    return samples, breathing, workouts, synced, previous_sports


def hr_by_day(days_back: int) -> dict[str, list[tuple[int, int]]]:
    first_day = datetime.now(ZoneInfo(LOCAL_TZ)).date() - timedelta(days=days_back)
    start = datetime.combine(first_day, datetime.min.time(), ZoneInfo(LOCAL_TZ)).isoformat()
    rows = query(read_query("HeartRate_Intraday", '"value"', f"time >= '{start}'"))
    out: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for s in rows:
        for ts, val in s["values"]:
            if val is not None and 20 <= float(val) <= 250:
                t = local_time(ts)
                out[t.date().isoformat()].append((int(t.timestamp()), int(val)))
    for d in out:
        out[d].sort()
    return out


def hourly_activity(days_back: int = 45) -> dict[str, list[tuple[float, float]]]:
    """Per LOCAL day: (local clock hour, steps) bins from Steps_Intraday."""
    rows = query(read_query("Steps_Intraday", 'SUM("value")',
                            f"time > now() - {days_back}d", "GROUP BY time(1h) fill(none)"))
    tz = ZoneInfo(LOCAL_TZ)
    out: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for s in rows:
        for ts, val in s["values"]:
            if val is None:
                continue
            t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz)
            out[t.strftime("%Y-%m-%d")].append((t.hour + t.minute / 60.0, float(val)))
    return out


def sleep_window_hours(days_back: int = 45) -> dict[str, tuple[float, float]]:
    windows = {d: (n.bedtime_h, n.wake_h) for d, n in sleep_by_day().items()}
    cutoff = (datetime.now(ZoneInfo(LOCAL_TZ)).date() - timedelta(days=days_back)).isoformat()
    return {d: w for d, w in windows.items() if d >= cutoff}


def write_points(lines: list[str]) -> None:
    body = "\n".join(lines).encode()
    req = urllib.request.Request(f"{INFLUX}/write?db={DB}&precision=s", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status not in (200, 204):
            raise RuntimeError(f"influx write {r.status}")


# --------------------------------------------------------------------------- #
# Scorers (ported from StrandAnalytics)
# --------------------------------------------------------------------------- #
def baseline(values: list[float], floor_spread: float, window: int = 30):
    """Trailing mean + sample-SD baseline. Returns (mean, spread, n)."""
    trailing = values[-window:]
    n = len(trailing)
    if n == 0:
        return None
    mean = sum(trailing) / n
    if n >= 2:
        sd = (sum((v - mean) ** 2 for v in trailing) / (n - 1)) ** 0.5
    else:
        sd = floor_spread * 1.253
    spread = max(floor_spread, sd) / 1.253
    return (mean, spread, n)


def zscore(value: float, mean: float, spread: float) -> float:
    return (value - mean) / max(1.253 * spread, 1e-9)


def recovery_terms(hrv, rhr, resp, sleep_perf, hrv_base, rhr_base, resp_base):
    terms = [("hrv", zscore(hrv, hrv_base[0], hrv_base[1]), W_HRV)]
    if rhr is not None and rhr_base and rhr_base[2] >= MIN_NIGHTS_SEED:
        terms.append(("rhr", zscore(rhr_base[0], rhr, rhr_base[1]), W_RHR))  # lower RHR -> higher
    if resp is not None and resp_base and resp_base[2] >= MIN_NIGHTS_SEED:
        terms.append(("resp", zscore(resp_base[0], resp, resp_base[1]), W_RESP))
    if sleep_perf is not None:
        terms.append(("sleep", (sleep_perf - SLEEP_CENTER) / SLEEP_SCALE, W_SLEEP))
    return terms


def score_terms(terms):
    tw = sum(w for _, _, w in terms)
    z = sum(zz * w for _, zz, w in terms) / tw
    return max(0.0, min(100.0, 100.0 / (1.0 + math.exp(max(-700.0, min(700.0, -LOGISTIC_K * (z - LOGISTIC_Z0)))))))


def recovery(hrv, rhr, resp, sleep_perf, hrv_base, rhr_base, resp_base, hrv_usable):
    if not hrv_usable or hrv_base is None:
        return None
    return score_terms(recovery_terms(hrv, rhr, resp, sleep_perf, hrv_base, rhr_base, resp_base))


def recovery_drivers(terms):
    """ChargeDrivers-style 'why is my recovery X': leave-one-out attribution —
    each factor's points = full score minus the score computed without it."""
    if len(terms) < 2:
        return {}
    full = score_terms(terms)
    return {k: round(full - score_terms([t for t in terms if t[0] != k]), 1)
            for k, _, _ in terms}


def illness(recent: dict[str, float | None], bases: dict[str, tuple | None]):
    """IllnessSignalEngine: illness-ward z per signal (RHR up, HRV down, resp up,
    skin-temp up), fire above z=2, sub-score min(40, 22*(z-2)), composite capped
    at 100. Returns (score, fired_count, level) — level 0 quiet / 1 mild / 2 raised.
    Unavailable (level -1) unless two recent signals each have >=14 baseline nights."""
    zs = []
    for key, direction in (("rhr", 1), ("hrv", -1), ("resp", 1), ("skin", 1)):
        value, base = recent.get(key), bases.get(key)
        if value is not None and base is not None and base[2] >= MIN_NIGHTS_TRUST:
            zs.append(direction * zscore(value, base[0], base[1]))
    # Unknown is a separate state: absence of evidence must not appear as green.
    if len(zs) < ILLNESS_MIN_SIGNALS:
        return 0.0, 0, -1
    fired = sum(z > ILLNESS_Z_FIRE for z in zs)
    score = min(100.0, sum(min(ILLNESS_CAP, ILLNESS_K * (z - ILLNESS_Z_FIRE))
                           for z in zs if z > ILLNESS_Z_FIRE))
    if fired < ILLNESS_MIN_SIGNALS or score < ILLNESS_MILD:
        return score, fired, 0
    return score, fired, (2 if score >= ILLNESS_RAISE else 1)


def vital_band(value: float | None, base):
    """VitalBands: personal in-range band once the baseline is trusted (>=14
    nights). Returns (lo, hi, in_range) or None while the baseline is forming."""
    if base is None or base[2] < MIN_NIGHTS_TRUST:
        return None
    mean, spread, _ = base
    half = BAND_SIGMA_K * 1.253 * spread
    lo, hi = mean - half, mean + half
    in_range = 1 if (value is not None and lo <= value <= hi) else 0 if value is not None else None
    return lo, hi, in_range


def fitness_age(rhr7: list[float], strains7: list[float]):
    """FitnessAgeEngine: Fitness Age = age + (rhrC*(RHR-65) - paiC*(PAI-5)) / ageC,
    clamped [20, 80]. RHR is the 7-night median; the HUNT PA-index is reconstructed
    from Strain (active day = effort >= 30/100; intensity*duration = mean active
    effort / 30, capped at 3). Returns (fitness_age, delta_years — positive means
    younger than your calendar age) or None under 4 RHR nights."""
    if len(rhr7) < FA_MIN_RHR_DAYS or len(strains7) < FA_MIN_RHR_DAYS:
        return None
    rhr_med = median(rhr7)
    active = [s * STRAIN_TO_100 for s in strains7 if s * STRAIN_TO_100 >= 30.0]
    freq = {0: 0.0, 1: 0.5, 2: 1.0, 3: 2.5, 4: 2.5}.get(len(active), 5.0)
    pai = freq * min(3.0, (sum(active) / len(active)) / 30.0) if active else 0.0
    age_c, rhr_c, pai_c = FA_COEFFS.get(USER_SEX, FA_COEFFS["male"])
    fa = USER_AGE + (rhr_c * (rhr_med - FA_RHR_REF) - pai_c * (pai - FA_PAI_REF)) / age_c
    fa = min(FA_MAX_AGE, max(FA_MIN_AGE, fa))
    return round(fa, 1), round(USER_AGE - fa, 1)


def forecast(recoveries: list[float], strains: list[float], sleep_hours: list[float]):
    """RecoveryForecaster: tomorrow-morning recovery = 14-night baseline mean plus
    three signed nudges — strain debt (today's effort vs recent average), sleep
    adequacy, and mean reversion against the recent slope — with a heuristic ± band
    (recent SD, floored, inflated while history is thin; not a confidence interval). Divergence from NOOP:
    'planned sleep tonight' isn't knowable here, so the 14-night average sleep
    stands in. Returns (value, band) or None under 5 recovery nights."""
    rec = recoveries[-FC_WINDOW:]
    if len(rec) < FC_MIN_NIGHTS:
        return None
    center = sum(rec) / len(rec)
    adj_strain = 0.0
    eff = [s * STRAIN_TO_100 for s in strains[-FC_WINDOW:]]
    if eff:
        excess = FC_STRAIN_W * (eff[-1] - sum(eff) / len(eff)) / FC_EFFORT_SPREAD
        adj_strain = -max(-FC_STRAIN_CAP, min(FC_STRAIN_CAP, excess))
    adj_sleep = 0.0
    if sleep_hours:
        window = sleep_hours[-FC_WINDOW:]
        planned = sum(window) / len(window)
        adj_sleep = FC_SLEEP_W * max(-1.0, min(FC_SLEEP_OVER_CAP,
                                               planned / (SLEEP_NEED_MIN / 60.0) - 1.0))
    n = len(rec)
    xm = (n - 1) / 2
    slope = sum((i - xm) * (rec[i] - center) for i in range(n)) / sum((i - xm) ** 2 for i in range(n))
    adj_revert = -max(-FC_REVERSION_CAP, min(FC_REVERSION_CAP, FC_REVERSION_W * slope))
    value = max(0.0, min(100.0, center + adj_strain + adj_sleep + adj_revert))
    sd = (sum((r - center) ** 2 for r in rec) / (n - 1)) ** 0.5 if n >= 2 else 0.0
    band = max(FC_MIN_BAND, sd) + (FC_THIN_BAND if n < FC_TRUSTED_NIGHTS else 0.0)
    return round(value, 1), round(band, 1)


def wrap24(h: float) -> float:
    return h % 24.0


def signed_hour_delta(a: float, b: float) -> float:
    """Signed shortest delta in hours from a to b on the 24 h clock, in (-12, 12]."""
    d = (b - a) % 24.0
    return d - 24.0 if d > 12.0 else d


def cosinor(bins: list[tuple[float, float]]):
    """Single-component cosinor: fit y = M + beta*cos(wt) + gamma*sin(wt) by OLS
    (Cramer's rule on the 3x3 normal equations). Returns (mesor, amplitude,
    acrophase_hours — clock time of the activity PEAK) or None if degenerate."""
    if len(bins) < 3:
        return None
    w = 2.0 * math.pi / 24.0
    n = float(len(bins))
    sy = sc = ss = scc = sss = scs = syc = sys_ = 0.0
    for hour, y in bins:
        c, s = math.cos(w * hour), math.sin(w * hour)
        sy += y; sc += c; ss += s
        scc += c * c; sss += s * s; scs += c * s
        syc += y * c; sys_ += y * s
    det = (n * (scc * sss - scs * scs) - sc * (sc * sss - scs * ss)
           + ss * (sc * scs - scc * ss))
    if abs(det) <= 1e-12:
        return None
    det_m = (sy * (scc * sss - scs * scs) - sc * (syc * sss - scs * sys_)
             + ss * (syc * scs - scc * sys_))
    det_b = (n * (syc * sss - scs * sys_) - sy * (sc * sss - scs * ss)
             + ss * (sc * sys_ - syc * ss))
    det_g = (n * (scc * sys_ - syc * scs) - sc * (sc * sys_ - syc * ss)
             + sy * (sc * scs - scc * ss))
    m, beta, gamma = det_m / det, det_b / det, det_g / det
    amplitude = (beta * beta + gamma * gamma) ** 0.5
    phase = wrap24(math.atan2(gamma, beta) / w)
    return m, amplitude, phase


def estimate_phase(bins, days_observed: int, wake_hour: float):
    """CircadianEngine.estimatePhase: (temp_min_h, acrophase_h, offset_min,
    confidence 0 unreadable / 1 wide / 2 solid, rel_amplitude) or None.
    offset_min > 0 = body clock later than the schedule implies (night-owl lean)."""
    fit = cosinor(bins)
    if fit is None:
        return None
    mesor, amplitude, acro = fit
    rel_amp = amplitude / abs(mesor) if mesor != 0 else 0.0
    temp_min = wrap24(acro - CIRC_ACRO_AFTER_CBT)
    if days_observed < CIRC_MIN_DAYS or rel_amp < CIRC_MIN_REL_AMP:
        return temp_min, acro, 0.0, 0, rel_amp
    ideal_temp_min = wrap24(wake_hour - CIRC_CBT_BEFORE_WAKE)
    offset_min = signed_hour_delta(ideal_temp_min, temp_min) * 60.0
    conf = 2 if days_observed >= CIRC_GOOD_DAYS else 1
    return temp_min, acro, round(offset_min, 1), conf, rel_amp


def clock(hour: float) -> str:
    h = wrap24(hour)
    hh, mm = int(h), int(round((h - int(h)) * 60))
    if mm == 60:
        hh, mm = (hh + 1) % 24, 0
    return f"{hh:02d}:{mm:02d}"


def plan_shift(shift_hours: float, sleep_hour: float, wake_hour: float) -> str:
    """CircadianEngine.planShift: stepped ~1 h/day light + sleep-timing plan.
    Positive shift = ADVANCE (eastward / earlier); negative = DELAY (westward).
    Light and sleep timing only — never a supplement."""
    magnitude = abs(shift_hours)
    if magnitude < 0.5:
        return "No meaningful body-clock shift needed — you're about aligned."
    advancing = shift_hours > 0
    days = math.ceil(magnitude / CIRC_SHIFT_PER_DAY)
    out = [f"Shifting your clock {magnitude:.1f} h {'earlier' if advancing else 'later'}, "
           f"about an hour a day ({days} days). Light and sleep timing only.\n"]
    cumulative = 0.0
    for i in range(1, days + 1):
        cumulative += min(CIRC_SHIFT_PER_DAY, magnitude - cumulative)
        signed = -cumulative if advancing else cumulative
        sleep, wake = wrap24(sleep_hour + signed), wrap24(wake_hour + signed)
        if advancing:
            light = f"bright light {clock(wake)}–{clock(wake + 2)}, dim from {clock(sleep - 2)}"
        else:
            light = f"bright light {clock(sleep - 3)}–{clock(sleep - 1)}, easy on bright mornings"
        out.append(f"  Day {i}: sleep {clock(sleep)} → wake {clock(wake)} | {light}")
    return "\n".join(out)


def rmssd_norm(age: float) -> float:
    """Nocturnal RMSSD ~50th percentile by age, piecewise-linear between anchors."""
    a = VIT_RMSSD_NORM
    if age <= a[0][0]:
        return a[0][1]
    for i in range(1, len(a)):
        if age <= a[i][0]:
            (a0, v0), (a1, v1) = a[i - 1], a[i]
            return v0 + (v1 - v0) * (age - a0) / (a1 - a0)
    return a[-1][1]


def vitality(rhr14, hrv14, sleep_h14, steps14):
    """Experimental 0-100 Vitality + Body Age from up to 5 wearable factors.
    Returns (vitality, body_age, delta_years, {factor: years}) or None under 3
    factors. Positive years in the breakdown = ages you; negative = protective."""
    def clamp(v, lo, hi):
        return min(hi, max(lo, v))
    rhr14, hrv14, sleep_h14, steps14 = (xs if len(xs) >= 7 else []
                                     for xs in (rhr14, hrv14, sleep_h14, steps14))
    contribs = {}
    if rhr14:
        contribs["rhr"] = ((sum(rhr14) / len(rhr14) - 65) / 10) * 0.100
    if sleep_h14:
        dev = max(0.0, abs(sum(sleep_h14) / len(sleep_h14) - 7.5) - 0.5)
        contribs["sleep"] = clamp(dev, 0, 3) * 0.110
    good = [h for h in sleep_h14 if h > 0]
    if len(good) >= 3:
        mean = sum(good) / len(good)
        cv = (sum((h - mean) ** 2 for h in good) / len(good)) ** 0.5 / mean
        contribs["consistency"] = (0.75 - clamp(1 - cv, 0, 1)) * 0.450
    if hrv14:
        norm = rmssd_norm(USER_AGE)
        contribs["hrv"] = clamp((norm - sum(hrv14) / len(hrv14)) / norm, -1, 1) * 0.160
    if steps14:
        deficit = (7000 - clamp(sum(steps14) / len(steps14), 0, 11000)) / 1000
        contribs["steps"] = clamp(deficit, -4, 4) * 0.064
    if len(contribs) < VIT_MIN_FACTORS:
        return None
    delta_age = sum(contribs.values()) * VIT_SHRINK / VIT_LN_PER_YEAR  # +ve = ages you
    body_age = clamp(USER_AGE + delta_age, VIT_MIN_AGE, VIT_MAX_AGE)
    delta = USER_AGE - body_age
    vit = clamp(50 + delta * VIT_PER_YEAR, 0, 100)
    years = {k: round(v * VIT_SHRINK / VIT_LN_PER_YEAR, 2) for k, v in contribs.items()}
    return round(vit, 1), round(body_age, 1), round(delta, 1), years


def build_insight(recs: list[float], debt_h: float | None, ill: int | None) -> str:
    """Describe the available evidence without interpreting missing values as normal."""
    parts = []
    if recs:
        last, mean = recs[-1], sum(recs) / len(recs)
        trend = "above" if last > mean + 5 else "below" if last < mean - 5 else "in line with"
        parts.append(f"Recovery is {last:.0f}, {trend} your recent average of {mean:.0f}.")
    if debt_h is not None:
        if debt_h < -2:
            parts.append(f"Recorded sleep is {-debt_h:.1f} h below your target across the available nights. "
                         "Allow more time for sleep if you can.")
        elif debt_h > 2:
            parts.append(f"Recorded sleep is {debt_h:.1f} h above your target across the available nights.")
        else:
            parts.append("Recorded sleep is close to your configured sleep target.")
    if ill is not None:
        levels = {
            -1: "Vital watch is learning: at least two signals need 14 baseline nights and recent readings.",
            0: "No corroborated multi-signal anomaly detected in the available readings.",
            1: "Mild multi-signal anomaly. Check recent sleep, travel, alcohol, and how you feel.",
            2: "Multiple body signals have changed against your baseline. Consider a calmer day and check how you feel.",
        }
        parts.append(levels[ill])
    return " ".join(parts) or "Not enough data yet. Insights appear as history accrues."


def sleep_debt(series: list[tuple[str, float]]):
    """Signed balance over 14 calendar days. Missing nights are unknown."""
    usable = {d: m for d, m in series if math.isfinite(m) and m > 0}
    out: dict[str, tuple[float, float]] = {}
    for d, slept in sorted(usable.items()):
        window = calendar_days(d, SLEEP_DEBT_WINDOW)
        balance = sum(usable[x] - SLEEP_NEED_MIN for x in window if x in usable)
        out[d] = (round(balance, 1), slept - SLEEP_NEED_MIN)
    return out


def sleep_performance(minutes_asleep: float | None) -> float | None:
    if minutes_asleep is None or minutes_asleep <= 0:
        return None
    return min(1.0, minutes_asleep / SLEEP_NEED_MIN)


def hr_intervals(hr: list[tuple[int, int]]) -> list[tuple[int, float]]:
    """Observed (bpm, minutes), sorted and deduplicated. Never bridge gaps.

    Estimate cadence from intervals up to one minute. Each sample represents at
    most that cadence (capped at 60 seconds); the final sample gets one interval.
    Coverage is an estimate, not proof that the device was worn continuously.
    """
    samples = sorted({t: bpm for t, bpm in hr if 20 <= bpm <= 250}.items())
    gaps = [b[0] - a[0] for a, b in zip(samples, samples[1:])]
    short = [g for g in gaps if 0 < g <= 60]
    if not short:
        return []
    cadence = median(short)
    return [(bpm, min(gap, cadence) / 60)
            for (_, bpm), gap in zip(samples, gaps + [cadence])]


def strain(hr: list[tuple[int, int]], max_hr: float, resting_hr: float):
    intervals = hr_intervals(hr)
    if math.fsum(minutes for _, minutes in intervals) < MIN_HR_COVERAGE_MIN or max_hr <= resting_hr:
        return None
    reserve = max_hr - resting_hr
    trimp = 0.0
    for bpm, minutes in intervals:
        pct = (bpm - resting_hr) / reserve * 100.0
        for threshold, weight in EDWARDS:
            if pct >= threshold:
                trimp += weight * minutes
                break
    return round(min(MAX_STRAIN, MAX_STRAIN * math.log1p(trimp) / math.log(STRAIN_DENOM)), 2)


# --------------------------------------------------------------------------- #
def main(hr_days_back: int = 21) -> None:
    hrv = daily("HRV", "dailyRmssd")
    rhr = daily("RestingHR", "value")
    resp = daily("BreathingRate", "value")
    skin = daily("Skin Temperature Variation", "RelativeValue")
    steps_d = daily("Total Steps", "value")
    nights = sleep_by_day()
    asleep = {d: n.asleep_min for d, n in nights.items()}
    sleep_windows = {d: (n.bedtime_h, n.wake_h) for d, n in nights.items()}
    hr_days = hr_by_day(days_back=hr_days_back)
    debt = sleep_debt(sorted(asleep.items()))
    activity = hourly_activity()

    days = sorted(set(hrv) | set(rhr) | set(resp) | set(skin) | set(asleep) | set(hr_days) | set(steps_d))
    today = datetime.now(ZoneInfo(LOCAL_TZ)).date().isoformat()
    days = [d for d in days if d <= today]
    band_sources = (("resting_hr", rhr), ("hrv", hrv), ("resp_rate", resp), ("skin_temp_dev", skin))
    dev = DEVICE.replace("\\", "\\\\").replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")
    dev += f",model={METRIC_MODEL}"
    lines: list[str] = []
    summary = []
    # Strain beyond the 21-day intraday window comes from what earlier runs wrote;
    # fresh in-loop values overwrite. Recoveries accumulate in-loop for the forecast.
    strain_by_day = daily("Strain", "value")
    hr_coverage = daily("MetricQuality", "hr_minutes")
    hr_cutoff = (date.fromisoformat(today) - timedelta(days=hr_days_back)).isoformat()
    rec_by_day: dict[str, float] = {}

    def recent2(vals: dict[str, float], i: int):
        """Mean over the last two days ending at days[i] (IllnessSignalEngine's recent window)."""
        xs = [vals[x] for x in calendar_days(days[i], 2) if x in vals]
        return sum(xs) / len(xs) if xs else None

    for i, d in enumerate(days):
        prior = calendar_days(d, 30, exclude_today=True)
        # Compare with prior nights so an anomaly cannot dilute its own baseline.
        hb = baseline([hrv[x] for x in prior if x in hrv], 5.0)
        rb = baseline([rhr[x] for x in prior if x in rhr], 2.0)
        pb = baseline([resp[x] for x in prior if x in resp], 0.5)
        sleep_perf = sleep_performance(asleep.get(d))
        hrv_usable = hb is not None and hb[2] >= MIN_NIGHTS_SEED

        rec = recovery(hrv.get(d), rhr.get(d), resp.get(d), sleep_perf, hb, rb, pb, hrv_usable) if d in hrv else None
        st = strain(hr_days.get(d, []), DEFAULT_MAX_HR, rhr[d]) if d in rhr else None
        if rec is not None:
            rec_by_day[d] = rec
        if st is not None:
            strain_by_day[d] = st
        elif d >= hr_cutoff:
            strain_by_day.pop(d, None)

        # Illness windows per IllnessSignalEngine: recent = last 2 days, baseline = the
        # ~28 days ending 3 days ago (so the anomaly can't contaminate its own baseline).
        base_days = calendar_days((date.fromisoformat(d) - timedelta(days=2)).isoformat(),
                                  28, exclude_today=True)
        recents = {"rhr": recent2(rhr, i), "hrv": recent2(hrv, i),
                   "resp": recent2(resp, i), "skin": recent2(skin, i)}
        bases = {k: baseline([vals[x] for x in base_days if x in vals], floor)
                 for k, vals, floor in (("rhr", rhr, 2.0), ("hrv", hrv, 5.0), ("resp", resp, 0.5), ("skin", skin, SKIN_SPREAD_C))}
        ill = illness(recents, bases)

        # Local midnight keeps each score on the date of the underlying readings.
        ts = int(datetime.combine(date.fromisoformat(d), datetime.min.time(),
                                  ZoneInfo(LOCAL_TZ)).timestamp())
        if rec is not None:
            lines.append(f"Recovery,Device={dev} value={rec:.1f} {ts}")
        if st is not None:
            lines.append(f"Strain,Device={dev} value={st:.2f} {ts}")
        if ill is not None:
            score, fired, level = ill
            lines.append(f"IllnessScore,Device={dev} value={score:.1f},signals={fired},level={level} {ts}")
        for key, vals in band_sources:
            # History EXCLUDES the displayed day (VitalBands.band contract).
            b = vital_band(vals.get(d), baseline([vals[x] for x in prior if x in vals], BAND_FLOORS[key]))
            if b:
                lo, hi, in_r = b
                fields = f"lo={lo:.2f},hi={hi:.2f}" + (f",in_range={in_r}" if in_r is not None else "")
                lines.append(f"VitalBand,Device={dev},metric={key} {fields} {ts}")
        if d in debt:
            balance, delta = debt[d]
            lines.append(f"SleepDebt,Device={dev} balance_min={balance:.1f},delta_min={delta:.1f} {ts}")
        week = calendar_days(d, 7)
        fa = fitness_age([rhr[x] for x in week if x in rhr],
                         [strain_by_day[x] for x in week if x in strain_by_day])
        if fa is not None:
            lines.append(f"FitnessAge,Device={dev} value={fa[0]},delta={fa[1]} {ts}")
        # Forecast made ON day d predicts d+1 morning — written at d+1 so it overlays
        # the actual Recovery it tried to predict.
        fc = forecast([rec_by_day[x] for x in calendar_days(d, FC_WINDOW) if x in rec_by_day],
                      [strain_by_day[x] for x in calendar_days(d, FC_WINDOW) if x in strain_by_day],
                      [asleep[x] / 60.0 for x in calendar_days(d, FC_WINDOW) if x in asleep])
        if fc is not None and d in rec_by_day and d in strain_by_day:
            tomorrow = date.fromisoformat(d) + timedelta(days=1)
            forecast_ts = int(datetime.combine(tomorrow, datetime.min.time(), ZoneInfo(LOCAL_TZ)).timestamp())
            lines.append(f"RecoveryForecast,Device={dev} value={fc[0]},band={fc[1]},"
                         f"lo={max(0, fc[0] - fc[1]):.1f},hi={min(100, fc[0] + fc[1]):.1f} {forecast_ts}")
        fortnight = calendar_days(d, 14)
        vit = vitality([rhr[x] for x in fortnight if x in rhr],
                       [hrv[x] for x in fortnight if x in hrv],
                       [asleep[x] / 60.0 for x in fortnight if x in asleep],
                       [steps_d[x] for x in fortnight if x in steps_d])
        if vit is not None:
            lines.append(f"Vitality,Device={dev} value={vit[0]},body_age={vit[1]},delta={vit[2]} {ts}")
        act_days = [x for x in fortnight if len(activity.get(x, [])) >= 6]
        wakes = sorted(sleep_windows[x][1] for x in fortnight if x in sleep_windows)
        if act_days and wakes:
            bins = [b for x in act_days for b in activity[x]]
            circ = estimate_phase(bins, len(act_days), wakes[len(wakes) // 2])
            if circ is not None and circ[3] >= 1:
                tmin, acro, off, conf, ramp = circ
                lines.append(f"Circadian,Device={dev} acrophase_h={acro:.2f},temp_min_h={tmin:.2f},"
                             f"offset_min={off},rel_amplitude={ramp:.3f},confidence={conf} {ts}")
        hr_minutes = (math.fsum(m for _, m in hr_intervals(hr_days.get(d, [])))
                      if d >= hr_cutoff else hr_coverage.get(d, 0.0))
        hr_coverage[d] = hr_minutes
        sleep_nights = sum(x in asleep for x in fortnight)
        trusted_signals = sum(recents[k] is not None and b is not None and b[2] >= MIN_NIGHTS_TRUST
                              for k, b in bases.items())
        inputs = len(recovery_terms(hrv[d], rhr.get(d), resp.get(d), sleep_perf, hb, rb, pb)) if rec is not None else 0
        lines.append(f"MetricQuality,Device={dev} hrv_nights={hb[2] if hb else 0},"
                     f"hr_minutes={hr_minutes:.1f},sleep_nights={sleep_nights},"
                     f"recovery_inputs={inputs},trusted_signals={trusted_signals} {ts}")
        # Explicit missing sentinels keep today's card from falling back to an older score.
        lines.append(f"DailyStatus,Device={dev} recovery={rec if rec is not None else -1:.1f},"
                     f"strain={st if st is not None else -1:.2f},"
                     f"sleep_hours={asleep[d] / 60 if d in asleep else -1:.2f},sleep_target={SLEEP_NEED_MIN / 60:.2f},"
                     f"sleep_balance={debt[d][0] / 60 if d in debt else -999:.2f},steps={steps_d.get(d, -1):.0f} {ts}")
        if i == len(days) - 1:
            # Driver breakdowns for the current day only — the "why" panels.
            if vit is not None:
                for factor, years in vit[3].items():
                    lines.append(f"VitalityDriver,Device={dev},factor={factor} years={years} {ts}")
            drivers = {}
            if rec is not None:
                terms = recovery_terms(hrv[d], rhr.get(d), resp.get(d), sleep_perf, hb, rb, pb)
                drivers = recovery_drivers(terms)
            for factor in ("hrv", "rhr", "resp", "sleep"):
                lines.append(f"RecoveryDriver,Device={dev},factor={factor} points={drivers.get(factor, -999)} {ts}")
        if rec is not None or st is not None or ill is not None:
            summary.append((d, rec, st, ill[2] if ill else 0, debt.get(d, (None,))[0]))

    # Daily conclusions, stamped on the latest scored day.
    if days:
        rec_series = [rec_by_day[x] for x in calendar_days(days[-1], 7) if x in rec_by_day]
        debt_last = debt[days[-1]][0] / 60 if days[-1] in debt else None
        ill_last = summary[-1][3] if summary else None
        text = build_insight(rec_series if days[-1] in rec_by_day else [], debt_last, ill_last)
        age_days = (date.fromisoformat(today) - date.fromisoformat(days[-1])).days
        coverage_text = f"Data through {days[-1]}. "
        if age_days > 1:
            coverage_text += f"Readings are {age_days} days old; sync before using these scores. "
        if days[-1] not in rec_by_day:
            coverage_text += "Recovery unavailable: needs today's HRV and 4 prior nights in the last 30 days. "
        coverage_text += f"Sleep recorded on {sleep_nights}/14 nights. HR coverage {hr_minutes / 60:.1f} h. "
        text = coverage_text + text
        esc = text.replace("\\", "\\\\").replace('"', '\\"')
        ts = int(datetime.combine(date.fromisoformat(days[-1]), datetime.min.time(),
                                  ZoneInfo(LOCAL_TZ)).timestamp())
        lines.append(f'Insight,Device={dev} text="{esc}" {ts}')
        print("insight:", text)

    lines.extend(insight_points(days=days or [today], nights=nights, hrv=hrv, rhr=rhr,
                                strains=strain_by_day, hr_coverage=hr_coverage,
                                need_min=SLEEP_NEED_MIN, timezone_name=LOCAL_TZ, tags=f"Device={dev}"))
    samples, breathing, workouts, synced, previous_sports = physiology_inputs()
    # This trace is a replaceable snapshot of today's main sleep. Raw samples and
    # daily summaries retain history; a corrected/missing night must clear the plot.
    query(f'DELETE FROM "OvernightTrace" WHERE "Device" = \'{influx_literal(DEVICE)}\' AND "model" = \'{METRIC_MODEL}\'')
    lines.extend(physiology_points(nights=nights, samples=samples, breathing=breathing,
                                  workouts=workouts, synced=synced, hrv=hrv, rhr=rhr,
                                  hr_coverage=hr_coverage, as_of=today, timezone_name=LOCAL_TZ,
                                  tags=f"Device={dev}", known_sports=previous_sports))
    if lines:
        write_points(lines)
    print(f"Wrote {len(lines)} points for {len(summary)} days.")
    print("day         Recovery  Strain  Illness  SleepDebt(h)")
    ill_names = {-1: "learning", 0: "quiet", 1: "MILD", 2: "RAISED"}
    for d, rec, st, lvl, bal in summary[-10:]:
        print(f"{d}  {('%.0f' % rec) if rec is not None else 'cold-start':>9}"
              f"  {('%.1f' % st) if st is not None else '—':>6}"
              f"  {ill_names[lvl]:>7}"
              f"  {('%+.1f' % (bal / 60.0)) if bal is not None else '—':>11}")


if __name__ == "__main__":
    import sys
    if "--plan-shift" in sys.argv:
        # Jet-lag / shift-work planner: `compute_metrics.py --plan-shift +6` for a
        # 6 h ADVANCE (eastward), `--plan-shift -3` for a 3 h delay (westward).
        # Uses your habitual sleep window from the last two weeks of sleep records.
        shift = float(sys.argv[sys.argv.index("--plan-shift") + 1])
        windows = sorted(sleep_window_hours(14).values())
        if not windows:
            raise SystemExit("No sleep records yet — can't derive your current sleep window.")
        sleeps = sorted(w[0] for w in windows)
        wakes = sorted(w[1] for w in windows)
        print(plan_shift(shift, sleeps[len(sleeps) // 2], wakes[len(wakes) // 2]))
    else:
        import argparse
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--hr-days", type=int, default=21,
                            help="intraday HR history to recompute (default: 21 days)")
        args = parser.parse_args()
        if not 1 <= args.hr_days <= 3660:
            parser.error("--hr-days must be between 1 and 3660")
        main(hr_days_back=args.hr_days)
