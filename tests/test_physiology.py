import ast
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from google_health_records import instant, physiology_record, workout_record
from physiology_insights import SleepWindow, Workout, overnight_hrv, associate_breathing, workout_patterns


class GoogleRecordTests(unittest.TestCase):
    def test_rfc3339_fractional_seconds_from_influx_and_google(self):
        for fraction in ['4', '44', '444', '4444', '44444', '444444', '444444444']:
            self.assertIsNotNone(instant('2026-03-01T22:00:00.' + fraction + 'Z'))

    def test_hrv_preserves_rmssd_sdnn_and_power_independently(self):
        point = {'heartRateVariability': {'sampleTime': {'physicalTime': '2026-03-01T22:00:00Z'},
                 'rootMeanSquareOfSuccessiveDifferencesMilliseconds': 40,
                 'metadata': {'highFrequencyPower': 100, 'lowFrequencyPower': 200}}}
        record = physiology_record(point, 'Tracker')
        self.assertEqual(record['fields']['rmssd_ms'], 40)
        self.assertEqual(record['fields']['sdnn_ms'], -999)
        self.assertEqual(record['fields']['hf_power'], 100)
        self.assertEqual(record['tags']['Device'], 'Tracker')
        point['heartRateVariability']['rootMeanSquareOfSuccessiveDifferencesMilliseconds'] = math.nan
        self.assertIsNone(physiology_record(point, 'Tracker'))

    def test_breathing_missing_stage_is_unknown_and_quality_zero_is_retained(self):
        point = {'respiratoryRateSleepSummary': {'sampleTime': {'physicalTime': '2026-03-01T22:00:00Z'},
                 'fullSleepStats': {'breathsPerMinute': 14, 'signalToNoise': 0}}}
        fields = physiology_record(point, 'Tracker')['fields']
        self.assertEqual(fields['full_brpm'], 14)
        self.assertEqual(fields['full_snr'], 0)
        self.assertEqual(fields['rem_brpm'], -999)

    def test_naive_timestamp_is_not_silently_assumed_utc(self):
        self.assertIsNone(physiology_record({'heartRateVariability': {
            'sampleTime': {'physicalTime': '2026-03-01T22:00:00'},
            'rootMeanSquareOfSuccessiveDifferencesMilliseconds': 40}}, 'Tracker'))

    def test_workout_uses_interval_and_millimeter_units_and_stable_provider_id(self):
        point = {'name': 'workout/123', 'exercise': {'exerciseType': 'RUNNING', 'displayName': 'Correr',
                 'interval': {'startTime': '2026-03-01T23:30:00Z', 'endTime': '2026-03-02T00:30:00Z'},
                 'activeDuration': '3000s', 'metricsSummary': {'distanceMillimeters': '5000000',
                                                            'averageHeartRateBeatsPerMinute': 145}}}
        record = workout_record(point, 'Tracker')
        self.assertEqual(record['fields']['distance_m'], 5000)
        self.assertEqual(record['fields']['duration_s'], 3600)
        self.assertEqual(record['fields']['active_duration_s'], 3000)
        self.assertEqual(record['tags']['sport'], 'RUNNING')
        point['exercise']['displayName'] = 'Running'
        self.assertEqual(record['tags']['workout_id'], workout_record(point, 'Tracker')['tags']['workout_id'])
        point['exercise']['interval']['endTime'] = '2026-03-01T23:00:00Z'
        self.assertIsNone(workout_record(point, 'Tracker'))


class OvernightTests(unittest.TestCase):
    def test_interval_matching_excludes_nap_and_waking_samples(self):
        result = overnight_hrv(SleepWindow(1000, 3400), [(700, 200), (1000, 40), (1600, 50), (3400, 200)])
        self.assertEqual(result['samples'], 2)
        self.assertEqual(result['median_ms'], 45)
        self.assertEqual(result['sampled_pct'], 25)
        self.assertNotIn('half_change_ms', result)

    def test_half_change_requires_samples_across_both_halves(self):
        samples = [(i*300, 40 if i < 48 else 50) for i in range(96)]
        result = overnight_hrv(SleepWindow(0, 28800), samples + samples)
        self.assertEqual(result['samples'], 96)
        self.assertEqual(result['half_change_ms'], 10)
        self.assertEqual(result['sampled_pct'], 100)
        self.assertNotIn('half_change_ms', overnight_hrv(SleepWindow(0, 28800), samples[:12] + samples[-12:]))

    def test_breathing_requires_unique_summary_within_actual_sleep(self):
        window = SleepWindow(1000, 2000)
        self.assertEqual(associate_breathing(window, [(900, {'full_brpm': 50})]), {})
        self.assertEqual(associate_breathing(window, [(2000, {'full_brpm': 14})]), {'full_brpm': 14})
        self.assertEqual(associate_breathing(window, [(1000, {'full_brpm': 14}), (2000, {'full_brpm': 15})]), {})


class WorkoutPatternTests(unittest.TestCase):
    def setUp(self):
        self.end = datetime(2026, 12, 5, 12, tzinfo=ZoneInfo('Europe/Madrid'))
        self.dates = [(self.end - timedelta(days=i)).date().isoformat() for i in range(120)]
        self.workouts = [Workout(str(i), 'RUNNING', self.end-timedelta(days=i, hours=2), self.end-timedelta(days=i, hours=1))
                         for i in range(8, 89, 10)]
        self.hrv = dict.fromkeys(self.dates, 50)
        for w in self.workouts:
            for i, delta in [(1, -5), (2, -2), (3, 0)]:
                self.hrv[(w.end + timedelta(days=i)).date().isoformat()] += delta
        self.args = dict(workouts=self.workouts, outcomes={'hrv': self.hrv}, synced=set(self.dates),
                         hr_minutes=dict.fromkeys(self.dates, 1440), as_of=self.dates[0])

    def test_known_association_and_followup_are_explainable(self):
        results = workout_patterns(**self.args)
        self.assertEqual([r['delta'] for r in results], [-5, -2, 0])
        self.assertTrue(all(r['pairs'] == 9 for r in results))
        self.assertTrue(all(r['rest_days'] >= 7 for r in results))

    def test_duplicate_sessions_do_not_inflate_evidence(self):
        result = workout_patterns(**{**self.args, 'workouts': self.workouts*2})
        self.assertEqual(result[0]['pairs'], 9)

    def test_missing_sync_or_hr_coverage_never_means_rest(self):
        for key, value in [('synced', set()), ('hr_minutes', {})]:
            results = workout_patterns(**{**self.args, key: value})
            self.assertTrue(all(r['delta'] is None for r in results))
            self.assertTrue(all(r['rest_days'] == 0 for r in results))

    def test_overlapping_workouts_censor_later_followups(self):
        extra = [Workout('extra'+w.identity, 'BIKING', w.start+timedelta(days=2), w.end+timedelta(days=2))
                 for w in self.workouts]
        results = workout_patterns(**{**self.args, 'workouts': self.workouts+extra})
        running = [r for r in results if r['sport']=='RUNNING']
        self.assertIsNotNone(running[0]['delta'])
        self.assertTrue(all(r['pairs']==0 for r in running[1:]))

    def test_missing_outcomes_are_not_interpolated(self):
        hrv = dict(self.hrv)
        for w in self.workouts:
            del hrv[(w.end + timedelta(days=1)).date().isoformat()]
        results = workout_patterns(**{**self.args, 'outcomes': {'hrv': hrv}})
        self.assertEqual(results[0]['pairs'], 0)
        self.assertIsNone(results[0]['delta'])

    def test_cross_midnight_workouts_anchor_to_local_end_date(self):
        crossing = [Workout(w.identity, w.sport, w.end.replace(hour=23)-timedelta(days=1),
                            w.end.replace(hour=1)) for w in self.workouts]
        results = workout_patterns(**{**self.args, 'workouts': crossing})
        self.assertEqual(results[0]['pairs'], 9)
        self.assertEqual(results[0]['delta'], -5)

    def test_removed_sport_gets_explicit_withheld_snapshot(self):
        results = workout_patterns(**{**self.args, 'workouts': [], 'known_sports': {'RUNNING'}})
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r['pairs'] == 0 and r['delta'] is None for r in results))


class WorkoutBackfillTests(unittest.TestCase):
    def setUp(self):
        script = ast.parse((Path(__file__).resolve().parents[1] / 'Fitbit_Fetch.py').read_text())
        fn = next(n for n in script.body if isinstance(n, ast.FunctionDef) and n.name == 'record_google_workouts')
        class LocalZone(ZoneInfo):
            def localize(self, dt):
                return dt.replace(tzinfo=self)
        from types import SimpleNamespace
        self.namespace = dict(datetime=datetime, timedelta=timedelta, LOCAL_TIMEZONE=LocalZone('Europe/Madrid'),
                              time=SimpleNamespace(time=lambda:123), DEVICENAME='Tracker', collected_records=[],
                              get_google_datapoints_for_date=Mock(return_value=[]), workout_record=workout_record,
                              logging=Mock(), requests=SimpleNamespace(exceptions=SimpleNamespace(RequestException=OSError)))
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<fetcher>', 'exec'), self.namespace)

    def test_fetcher_requests_every_calendar_date_and_records_empty_days(self):
        self.namespace['record_google_workouts']('2026-03-01', '2026-03-03')
        calls = self.namespace['get_google_datapoints_for_date'].call_args_list
        self.assertEqual([c.args[1] for c in calls], ['2026-03-01','2026-03-02','2026-03-03'])
        self.assertEqual(len(self.namespace['collected_records']), 3)
        self.assertTrue(all(r['fields']['complete']==1 for r in self.namespace['collected_records']))

    def test_failed_or_invalid_workout_import_does_not_establish_rest(self):
        self.namespace['get_google_datapoints_for_date'].side_effect = OSError('API unavailable')
        self.namespace['record_google_workouts']('2026-03-01', '2026-03-01')
        self.assertEqual(self.namespace['collected_records'], [])
        self.namespace['get_google_datapoints_for_date'].side_effect = None
        self.namespace['get_google_datapoints_for_date'].return_value = [({'exercise': {}}, '2026-03-01')]
        self.namespace['record_google_workouts']('2026-03-01', '2026-03-01')
        self.assertEqual(self.namespace['collected_records'][0]['fields']['complete'], 0)

    def test_today_is_not_a_completed_empty_day(self):
        today = datetime.now(ZoneInfo('Europe/Madrid')).date().isoformat()
        self.namespace['record_google_workouts'](today, today)
        self.assertEqual(self.namespace['collected_records'][0]['fields']['complete'], 0)

    def test_undated_api_records_cannot_turn_into_an_empty_workout_day(self):
        script = ast.parse((Path(__file__).resolve().parents[1] / 'Fitbit_Fetch.py').read_text())
        fn = next(n for n in script.body if isinstance(n, ast.FunctionDef) and n.name == 'get_google_datapoints_for_date')
        self.namespace['pytz'] = Mock(utc=timezone.utc)
        self.namespace.update(request_google_data_points_list=Mock(return_value={'dataPoints': [{'exercise': {}}]}),
                              parse_google_datapoint_timestamp=Mock(return_value=None))
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<fetcher>', 'exec'), self.namespace)
        with self.assertRaises(RuntimeError):
            self.namespace['get_google_datapoints_for_date']('exercise', '2026-03-01')
