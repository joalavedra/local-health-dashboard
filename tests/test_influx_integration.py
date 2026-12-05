"""Run against an isolated InfluxDB 1.x: HEALTH_TEST_INFLUX_URL=http://localhost:18086.

Each test owns a temporary database. No Google account or health data is used.
"""
import contextlib
import io
import json
from pathlib import Path
import os
import unittest
import uuid
import urllib.error
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import compute_metrics as metrics


@unittest.skipUnless(os.environ.get('HEALTH_TEST_INFLUX_URL'), 'requires an isolated InfluxDB 1.x')
class InfluxIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.scope = contextlib.ExitStack()
        self.addCleanup(self.scope.close)
        for name, value in {'INFLUX': os.environ['HEALTH_TEST_INFLUX_URL'],
                            'DB': 'verify_' + uuid.uuid4().hex, 'DEVICE': 'Test_Tracker',
                            'LOCAL_TZ': 'Europe/Madrid'}.items():
            self.scope.enter_context(patch.object(metrics, name, value))
        metrics.query(f'CREATE DATABASE "{metrics.DB}"')
        self.addCleanup(lambda: metrics.query(f'DROP DATABASE "{metrics.DB}"'))

    def test_end_to_end_scoring_missing_data_and_repeatability(self):
        today = datetime.now(ZoneInfo(metrics.LOCAL_TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
        lines = []
        for i in range(32):
            day = today - timedelta(days=31-i)
            ts = int(day.timestamp())
            if i < 31:
                lines.append(f'HRV,Device=Test_Tracker dailyRmssd=50 {ts}')
            lines.extend([f'RestingHR,Device=Test_Tracker value=60 {ts}',
                          f'BreathingRate,Device=Test_Tracker value=14 {ts}',
                          f'Skin\\ Temperature\\ Variation,Device=Test_Tracker RelativeValue=0 {ts}',
                          f'Total\\ Steps,Device=Test_Tracker value=8000 {ts}',
                          # Prior evening's main sleep wakes on this day.
                          f'Sleep\\ Summary,Device=Test_Tracker,isMainSleep=True minutesAsleep={240 if i==31 else 450},minutesInBed=480 {ts-3600}',
                          f'HRV,Device=Other_Tracker dailyRmssd=999 {ts}',
                          # Old scoring model must be ignored.
                          f'Strain,Device=Test_Tracker value=21 {ts}'])
            for minute in range(120):
                lines.append(f'HeartRate_Intraday,Device=Test_Tracker value=140 {ts+minute*60}')
        metrics.write_points(lines)
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        latest = metrics.query(metrics.read_query('DailyStatus', 'recovery, sleep_hours', '', 'ORDER BY time DESC LIMIT 1'))
        self.assertEqual(latest[0]['values'][0][1:], [-1, 4])
        drivers = metrics.query(metrics.read_query('RecoveryDriver', 'last(points)', suffix='GROUP BY factor'))
        self.assertEqual([s['values'][0][1] for s in drivers], [-999] * 4)
        self.assertEqual(set(metrics.daily('HRV', 'dailyRmssd').values()), {50})
        quality = metrics.query(metrics.read_query('MetricQuality', 'hrv_nights, hr_minutes, sleep_nights', '', 'ORDER BY time DESC LIMIT 1'))
        self.assertEqual(quality[0]['values'][0][1:], [30, 120, 14])
        self.assertEqual(list(metrics.daily('IllnessScore', 'level').values())[-1], 0)
        strain = metrics.daily('Strain', 'value')
        self.assertTrue(strain)
        self.assertTrue(all(0 <= s <= 21 for s in strain.values()))
        # Execute the dashboard's active raw queries against the same real database.
        dashboard = json.loads((Path(__file__).resolve().parents[1] /
                                'provisioning/dashboards/health-stats.json').read_text())
        def panels(items):
            for panel in items:
                yield panel
                yield from panels(panel.get('panels', []))
        for panel in panels(dashboard['panels']):
            for target in panel.get('targets', []):
                if target.get('rawQuery'):
                    q = target['query'].replace('$Device', 'Test_Tracker').replace('$TimeZone', 'Europe/Madrid')
                    q = q.replace('$timeFilter', 'time > now() - 40d')
                    q = q.replace('${__from:date:iso}', (today - timedelta(days=32)).isoformat())
                    q = q.replace('${__to:date:iso}', (today + timedelta(days=1)).isoformat())
                    q = q.replace('$__interval', '1d')
                    with self.subTest(panel=panel['title'], ref=target['refId']):
                        metrics.query(q)
        before = metrics.query(metrics.read_query('Recovery', 'count(value)'))
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        self.assertEqual(before, metrics.query(metrics.read_query('Recovery', 'count(value)')))
        # A newly synced HRV replaces the explicit unknown with a current score.
        metrics.write_points([f'HRV,Device=Test_Tracker dailyRmssd=50 {int(today.timestamp())}'])
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        status = metrics.query(metrics.read_query('DailyStatus', 'recovery', '', 'ORDER BY time DESC LIMIT 1'))
        self.assertGreater(status[0]['values'][0][1], 0)
        # The four-hour night reduces recovery compared with the full prior night.
        recs = list(metrics.daily('Recovery', 'value').values())
        self.assertLess(recs[-1], recs[-2])

    def test_empty_database_is_a_valid_cold_start(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            metrics.main()
        self.assertEqual(metrics.daily('Recovery', 'value'), {})
        rows = metrics.query(metrics.read_query('PersonalPattern', 'estimated, paired_days'))
        self.assertEqual(len(rows[0]['values']), 4)
        self.assertTrue(all(row[1:] == [0, 0] for row in rows[0]['values']))

    def test_query_errors_are_not_silently_reported_as_no_data(self):
        with self.assertRaises((RuntimeError, urllib.error.HTTPError)):
            metrics.query('SELECT broken(')

    def test_sleep_details_and_personal_patterns_round_trip_and_clear_corrected_data(self):
        today = datetime.now(ZoneInfo(metrics.LOCAL_TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
        lines = []
        for i in range(100):
            ts = int((today - timedelta(days=99-i)).timestamp())
            slept = 360 + (i * 13 % 120)
            hrv = 50 + (slept / 60 - 7) * 5 + (i % 3) * 0.1
            lines.extend([
                f'HRV,Device=Test_Tracker dailyRmssd={hrv} {ts}',
                f'RestingHR,Device=Test_Tracker value={60 + i % 4} {ts}',
                f'Sleep\\ Summary,Device=Test_Tracker,isMainSleep=True minutesAsleep={slept},minutesInBed=480,minutesDeep=60,minutesREM=90 {ts-3600}',
                f'Strain,Device=Test_Tracker,model=2 value={8 + i % 9} {ts}',
                f'MetricQuality,Device=Test_Tracker,model=2 hr_minutes=1200 {ts}',
            ])
        metrics.write_points(lines)
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        breakdown = metrics.query(metrics.read_query('SleepBreakdown', 'deep_min, rem_min', suffix='ORDER BY time DESC LIMIT 1'))
        self.assertEqual(breakdown[0]['values'][0][1:], [60, 90])
        pattern = metrics.query(metrics.read_query('PersonalPattern', 'estimated, paired_days, slope',
                                                  "relationship = 'sleep_hrv'", 'ORDER BY time DESC LIMIT 1'))
        self.assertEqual(pattern[0]['values'][0][1], 1)
        self.assertEqual(pattern[0]['values'][0][2], 90)
        self.assertGreater(pattern[0]['values'][0][3], 0)
        # Recomputing a short HR window must not erase older saved coverage.
        earlier = (today - timedelta(days=60)).date().isoformat()
        self.assertEqual(metrics.daily('MetricQuality', 'hr_minutes')[earlier], 1200)
        strain_pattern = metrics.query(metrics.read_query('PersonalPattern', 'paired_days',
                                                          "relationship = 'strain_hrv'", 'ORDER BY time DESC LIMIT 1'))
        self.assertGreater(strain_pattern[0]['values'][0][1], 30)
        # A corrected source can remove variation; yesterday's numeric estimate must disappear.
        corrections = []
        for i in range(100):
            ts = int((today - timedelta(days=99-i)).timestamp())
            corrections.append(f'Sleep\\ Summary,Device=Test_Tracker,isMainSleep=True minutesAsleep=420 {ts-3600}')
        metrics.write_points(corrections)
        # Delete one session entirely, rather than filling it with zero sleep.
        removed = today - timedelta(days=5)
        metrics.query(f'DELETE FROM "Sleep Summary" WHERE "Device" = \'Test_Tracker\' AND time = {int(removed.timestamp()-3600)}s')
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        pattern = metrics.query(metrics.read_query('PersonalPattern', 'estimated, slope',
                                                  "relationship = 'sleep_hrv'", 'ORDER BY time DESC LIMIT 1'))
        self.assertEqual(pattern[0]['values'][0][1:], [0, -999])
        pair = metrics.query(metrics.read_query('PersonalPatternPair', 'eligible',
                                               f"relationship = 'sleep_hrv' AND time = {int(removed.timestamp())}s"))
        self.assertEqual(pair[0]['values'][0][1], 0)

    def test_hr_recompute_window_keeps_the_full_first_calendar_day(self):
        with patch.object(metrics, 'LOCAL_TZ', 'UTC'):
            first = (datetime.now(ZoneInfo('UTC')).replace(hour=0, minute=0, second=0, microsecond=0)
                     - timedelta(days=21))
            ts = int(first.timestamp())
            metrics.write_points([f'HeartRate_Intraday,Device=Test_Tracker value=120 {ts + minute*60}'
                                  for minute in range(1440)])
            readings = metrics.hr_by_day(21)[first.date().isoformat()]
            self.assertEqual(len(readings), 1440)
            self.assertEqual(readings[0][0], ts)

    def test_overnight_and_workout_streams_round_trip_and_clear_snapshots(self):
        today = datetime.now(ZoneInfo(metrics.LOCAL_TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(hours=2)
        end = today + timedelta(hours=6)
        ts = int(today.timestamp())
        # Seed the actual line-protocol shape generated by the adapters.
        lines = [f'Sleep\\ Summary,Device=Test_Tracker,isMainSleep=True minutesAsleep=450,minutesInBed=480,end_s={end.timestamp()} {int(start.timestamp())}',
                 f'ExerciseSync,Device=Test_Tracker complete=1i,batch_s=123 {ts-86400}']
        for i in range(96):
            lines.append(f'HRV\\ Samples,Device=Test_Tracker rmssd_ms={40 if i < 48 else 50} {int(start.timestamp())+i*300}')
        lines.append(f'Sleep\\ Breathing,Device=Test_Tracker full_brpm=14,deep_brpm=13,full_snr=0 {int(start.timestamp())}')
        lines.append(f'Workouts,Device=Test_Tracker,sport=RUNNING,workout_id=abc end_s={ts-3600},batch_s=123 {ts-7200}')
        metrics.write_points(lines)
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        summary = metrics.query(metrics.read_query('OvernightSummary', 'samples,median_ms,half_change_ms,full_brpm,rem_brpm,full_snr',
                                                   suffix='ORDER BY time DESC LIMIT 1'))
        self.assertEqual(summary[0]['values'][0][1:], [96,45,10,14,-1,0])
        inputs = metrics.physiology_inputs()
        self.assertEqual(len(inputs[2]), 1)
        self.assertEqual(inputs[2][0].sport, 'RUNNING')
        self.assertEqual(metrics.query(metrics.read_query('OvernightTrace', 'count(rmssd_ms)'))[0]['values'][0][1], 96)
        # Re-fetch reports the old workout deleted. Its stored row must be ignored.
        metrics.write_points([f'ExerciseSync,Device=Test_Tracker complete=1i,batch_s=124 {ts-86400}'])
        self.assertEqual(metrics.physiology_inputs()[2], [])
        metrics.query(f'DELETE FROM "Sleep Summary" WHERE "Device" = \'Test_Tracker\'')
        with contextlib.redirect_stdout(io.StringIO()):
            metrics.main()
        self.assertEqual(metrics.query(metrics.read_query('OvernightTrace', 'rmssd_ms')), [])
        summary = metrics.query(metrics.read_query('OvernightSummary', 'median_ms,full_brpm', suffix='ORDER BY time DESC LIMIT 1'))
        self.assertEqual(summary[0]['values'][0][1:], [-1,-1])
