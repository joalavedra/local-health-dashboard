import unittest
from datetime import date, timedelta
from unittest.mock import patch

import compute_metrics as metrics


class ScoringRegressionTests(unittest.TestCase):
    def test_strain_is_independent_of_sample_frequency(self):
        minute = [(t, 160) for t in range(0, 3600, 60)]
        second = [(t, 160) for t in range(3600)]
        self.assertAlmostEqual(metrics.strain(minute, 190, 60),
                               metrics.strain(second, 190, 60), places=2)

    def test_initial_gap_does_not_inflate_strain(self):
        regular = [(t, 160) for t in range(0, 7200, 10)]
        gapped = [(-3600, 160)] + regular
        self.assertAlmostEqual(metrics.strain(regular, 190, 60),
                               metrics.strain(gapped, 190, 60), delta=0.1)

    def test_duplicate_samples_do_not_multiply_strain(self):
        readings = [(t, 160) for t in range(0, 7200, 10)]
        self.assertEqual(metrics.strain(readings, 190, 60),
                         metrics.strain(readings + readings, 190, 60))

    def test_strain_never_exceeds_scale(self):
        readings = [(t, 240) for t in range(0, 86400, 60)]
        self.assertLessEqual(metrics.strain(readings, 190, 60), 21)

    def test_sleep_debt_expires_after_fourteen_calendar_days(self):
        series = [('2026-01-01', 120), ('2026-02-01', 480)]
        self.assertEqual(metrics.sleep_debt(series)['2026-02-01'][0], 0)

    def test_insufficient_illness_history_is_not_quiet(self):
        self.assertEqual(metrics.illness({'rhr': 60}, {})[2], -1)

    def test_untrusted_second_signal_cannot_raise_alert(self):
        bases = {'rhr': (60, 2, 20), 'resp': (14, 0.5, 1)}
        self.assertEqual(metrics.illness({'rhr': 80, 'resp': 20}, bases)[2], -1)

    def test_quiet_does_not_claim_all_vitals_are_normal(self):
        text = metrics.build_insight([], None, 0)
        self.assertNotIn('inside their normal range', text)


class CalendarAndInputTests(unittest.TestCase):
    def test_short_sleep_cannot_look_like_a_full_night(self):
        with patch.object(metrics, 'SLEEP_NEED_MIN', 480):
            self.assertEqual(metrics.sleep_performance(240), 0.5)
            self.assertEqual(metrics.sleep_performance(480), 1)
            self.assertEqual(metrics.sleep_performance(600), 1)
            self.assertIsNone(metrics.sleep_performance(None))

    def test_better_sleep_increases_recovery_with_same_vitals(self):
        base = (50, 5, 20)
        short = metrics.recovery(50, None, None, 0.5, base, None, None, True)
        full = metrics.recovery(50, None, None, 1, base, None, None, True)
        self.assertGreater(full, short)

    def test_calendar_window_excludes_the_current_day(self):
        self.assertEqual(metrics.calendar_days('2026-03-01', 2, exclude_today=True),
                         ['2026-02-27', '2026-02-28'])

    def test_local_midnight_stays_on_its_local_date(self):
        rows = [{'values': [['2026-03-01T23:00:00Z', 60]]}]
        with patch.object(metrics, 'LOCAL_TZ', 'Europe/Madrid'), patch.object(metrics, 'query', return_value=rows):
            self.assertEqual(metrics.daily('RestingHR', 'value'), {'2026-03-02': 60})

    def test_sleep_is_assigned_to_wake_date_across_dst(self):
        rows = [{'columns': ['time', 'minutesAsleep', 'minutesInBed'], 'values': [['2026-03-28T22:00:00Z', 420, 480]]}]
        with patch.object(metrics, 'LOCAL_TZ', 'Europe/Madrid'), patch.object(metrics, 'query', return_value=rows):
            nights = metrics.sleep_by_day()
        self.assertEqual(nights['2026-03-29'].asleep_min, 420)
        self.assertEqual((nights['2026-03-29'].bedtime_h, nights['2026-03-29'].wake_h), (23, 8))

    def test_invalid_sleep_is_unknown(self):
        rows = [{'columns': ['time', 'minutesAsleep', 'minutesInBed'], 'values': [['2026-03-01T22:00:00Z', 600, 400]]}]
        with patch.object(metrics, 'query', return_value=rows):
            self.assertEqual(metrics.sleep_by_day(), {})

    def test_device_names_are_escaped_in_queries(self):
        with patch.object(metrics, 'DEVICE', "Joan's tracker"):
            self.assertIn("Joan\\'s tracker", metrics.read_query('HRV', 'dailyRmssd'))

    def test_old_derived_scores_do_not_enter_new_model(self):
        self.assertIn('"model" = \'2\'', metrics.read_query('Strain', 'value'))
        self.assertNotIn('"model"', metrics.read_query('HRV', 'dailyRmssd'))

    def test_single_signal_does_not_raise_alert(self):
        bases = {'rhr': (60, 2, 20), 'hrv': (50, 5, 20)}
        self.assertEqual(metrics.illness({'rhr': 90, 'hrv': 50}, bases)[2], 0)

    def test_two_established_anomalies_raise_alert(self):
        bases = {'rhr': (60, 2, 20), 'hrv': (50, 5, 20)}
        self.assertEqual(metrics.illness({'rhr': 90, 'hrv': 10}, bases)[2], 2)

    def test_skin_temperature_uses_personal_baseline(self):
        bases = {'rhr': (60, 2, 20), 'skin': (1.5, 0.3, 20)}
        self.assertEqual(metrics.illness({'rhr': 90, 'skin': 1.5}, bases)[2], 0)

    def test_no_fitness_age_from_missing_activity(self):
        self.assertIsNone(metrics.fitness_age([60] * 7, []))

    def test_no_body_age_from_a_single_night(self):
        self.assertIsNone(metrics.vitality([60], [50], [8], [8000]))

    def test_sparse_heart_rate_is_not_a_zero_strain_day(self):
        self.assertIsNone(metrics.strain([(0, 60), (3600, 60)], 190, 60))

    def test_extreme_hrv_does_not_overflow_recovery(self):
        score = metrics.recovery(1, None, None, None, (10000, 1, 30), None, None, True)
        self.assertGreaterEqual(score, 0)
        self.assertLessEqual(score, 100)


class SleepStageAvailabilityTests(unittest.TestCase):
    def test_nonstaged_source_does_not_expose_stale_deep_and_rem(self):
        rows = [{'columns': ['time', 'minutesAsleep', 'minutesInBed', 'minutesDeep', 'minutesREM', 'hasDetailedStages'],
                 'values': [['2026-03-01T22:00:00Z', 420, 480, 60, 90, False]]}]
        with patch.object(metrics, 'query', return_value=rows):
            night = next(iter(metrics.sleep_by_day().values()))
        self.assertIsNone(night.deep_min)
        self.assertIsNone(night.rem_min)

    def test_legacy_all_zero_stages_are_unknown(self):
        rows = [{'columns': ['time', 'minutesAsleep', 'minutesInBed', 'minutesDeep', 'minutesREM'],
                 'values': [['2026-03-01T22:00:00Z', 420, 480, 0, 0]]}]
        with patch.object(metrics, 'query', return_value=rows):
            night = next(iter(metrics.sleep_by_day().values()))
        self.assertIsNone(night.deep_min)

    def test_known_zero_stage_is_preserved(self):
        rows = [{'columns': ['time', 'minutesAsleep', 'minutesInBed', 'minutesDeep', 'minutesREM', 'hasDetailedStages'],
                 'values': [['2026-03-01T22:00:00Z', 420, 480, 0, 90, True]]}]
        with patch.object(metrics, 'query', return_value=rows):
            night = next(iter(metrics.sleep_by_day().values()))
        self.assertEqual(night.deep_min, 0)
        self.assertEqual(night.rem_min, 90)


if __name__ == '__main__':
    unittest.main()
