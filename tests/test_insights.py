import math
import unittest
from datetime import date, timedelta

from health_insights import SleepNight, personal_pattern, schedule_variation, sleep_components


def series(days, value):
    start = date(2026, 1, 1)
    return {(start + timedelta(days=i)).isoformat(): value(i) for i in range(days)}


class SleepBreakdownTests(unittest.TestCase):
    def test_components_use_the_actual_night_and_personal_target(self):
        night = SleepNight(360, 480, 23, 7, 60, 90)
        fields = sleep_components(night, 480)
        self.assertEqual(fields['duration_pct'], 75)
        self.assertEqual(fields['efficiency_pct'], 75)
        self.assertAlmostEqual(fields['restorative_pct'], 100 * 150 / 360)
        self.assertEqual(fields['deep_min'], 60)
        self.assertEqual(fields['rem_min'], 90)

    def test_unknown_stages_are_not_zero(self):
        fields = sleep_components(SleepNight(420, 480, 23, 7, None, None), 480)
        self.assertNotIn('deep_min', fields)
        self.assertNotIn('rem_min', fields)
        self.assertNotIn('restorative_pct', fields)

    def test_long_sleep_does_not_exceed_target_percentage(self):
        fields = sleep_components(SleepNight(600, 660, 22, 9, 80, 120), 480)
        self.assertEqual(fields['duration_pct'], 100)

    def test_consistency_wraps_midnight(self):
        nights = [SleepNight(420, 480, h, 8, None, None) for h in [23.9, 0.1] * 4]
        result = schedule_variation(nights)
        self.assertAlmostEqual(result.bedtime_sd_min, 6, delta=0.1)
        self.assertAlmostEqual(result.wake_sd_min, 0)
        self.assertEqual(result.nights, 8)

    def test_consistency_requires_seven_nights(self):
        nights = [SleepNight(420, 480, 23, 7, None, None)] * 6
        self.assertIsNone(schedule_variation(nights).bedtime_sd_min)


class PersonalPatternTests(unittest.TestCase):
    def test_calendar_alignment_never_pairs_across_a_gap(self):
        outcome = series(20, lambda i: 50 + i)
        predictor = {'2026-01-08': 7, '2026-01-10': 9}
        result = personal_pattern(predictor=predictor, outcome=outcome, as_of='2026-01-20',
                                  lag_days=1, min_predictor_iqr=0.5)
        self.assertEqual([(p.day, p.predictor) for p in result.pairs],
                         [('2026-01-09', 7), ('2026-01-11', 9)])

    def test_sleep_aligns_with_its_wake_morning(self):
        result = personal_pattern(predictor={'2026-01-08': 7}, outcome=series(10, lambda i: 50),
                                  as_of='2026-01-10', lag_days=0, min_predictor_iqr=0.5)
        self.assertEqual(result.pairs[0].day, '2026-01-08')

    def test_insufficient_history_does_not_produce_an_estimate(self):
        result = personal_pattern(predictor=series(25, lambda i: 6 + i % 4),
                                  outcome=series(25, lambda i: 50 + i % 7), as_of='2026-01-25',
                                  lag_days=0, min_predictor_iqr=0.5)
        self.assertIsNone(result.estimate)
        self.assertIn('Building history', result.explanation)

    def test_partial_hr_days_are_excluded_from_training_patterns(self):
        outcome = series(80, lambda i: 50 + i % 7)
        result = personal_pattern(predictor=series(80, lambda i: 5 + i % 7), outcome=outcome,
                                  hr_minutes=series(80, lambda i: 900), as_of='2026-03-21',
                                  lag_days=1, min_predictor_iqr=2)
        self.assertEqual(result.pairs, ())
        self.assertIsNone(result.estimate)

    def test_flat_predictor_does_not_produce_a_pattern(self):
        result = personal_pattern(predictor=series(80, lambda i: 8), outcome=series(80, lambda i: 50 + i % 7),
                                  as_of='2026-03-21', lag_days=0, min_predictor_iqr=0.5)
        self.assertIsNone(result.estimate)
        self.assertIn('variation', result.explanation)

    def test_outcome_baseline_excludes_the_current_reading(self):
        outcome = series(8, lambda i: 80 if i == 7 else 50)
        result = personal_pattern(predictor={'2026-01-08': 8}, outcome=outcome,
                                  as_of='2026-01-08', lag_days=0, min_predictor_iqr=0.5)
        self.assertEqual(result.pairs[0].outcome_delta, 30)

    def test_future_and_old_dates_do_not_enter_pattern_window(self):
        result = personal_pattern(predictor=series(200, lambda i: 6 + i % 4),
                                  outcome=series(200, lambda i: 50 + i % 7),
                                  as_of='2026-05-01', lag_days=0, min_predictor_iqr=0.5)
        self.assertTrue(all('2026-02-01' <= p.day <= '2026-05-01' for p in result.pairs))

    def test_repeated_analysis_is_deterministic(self):
        kwargs = dict(predictor=series(100, lambda i: 6 + (i * 13 % 19) / 5),
                      outcome=series(100, lambda i: 50 + (i * 13 % 19) + math.sin(i)),
                      as_of='2026-04-10', lag_days=0, min_predictor_iqr=0.5)
        result = personal_pattern(**kwargs)
        self.assertIsNotNone(result.estimate)
        self.assertGreater(result.estimate.slope, 0)
        self.assertGreater(result.estimate.lo, 0)
        self.assertEqual(result, personal_pattern(**kwargs))

    def test_pattern_without_a_direction_reports_uncertainty(self):
        # Every complete week contains the same balanced mix; no overall slope.
        xs = [6, 7, 8, 6, 7, 8, 7]
        ys = [49, 51, 49, 51, 49, 51, 50]
        result = personal_pattern(predictor=series(100, lambda i: xs[i % 7]),
                                  outcome=series(100, lambda i: ys[i % 7]),
                                  as_of='2026-04-10', lag_days=0, min_predictor_iqr=0.5)
        self.assertIsNotNone(result.estimate)
        self.assertIn('uncertain', result.explanation)
