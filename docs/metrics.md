# Metric definitions and limits

The daily view separates recorded measurements, personal comparisons, and experimental estimates. These scores are local adaptations. They do not reproduce the proprietary WHOOP algorithms.

## Recovery

Recovery compares today's HRV with the previous 30 calendar days. It needs a valid HRV reading today and at least four prior HRV nights. Today's reading never enters its own baseline.

| Input | Default weight | Comparison |
|---|---:|---|
| HRV | 60% | Higher than your prior baseline increases recovery. |
| Resting heart rate | 20% | Lower than your prior baseline increases recovery. |
| Sleep | 15% | Time asleep divided by `SLEEP_NEED_HOURS`, capped at 100%. |
| Respiration | 5% | Lower than your prior baseline increases recovery. |

Resting HR and respiration each need four prior readings. Missing inputs are omitted and the remaining weights are renormalized. An HRV-only score therefore has less supporting evidence than a score with all four inputs. `MetricQuality.recovery_inputs` records the number of inputs.

The weighted result passes through the inherited logistic transform. A recovery of 70 is a model output, not a 70% probability of being ready to train. The driver panel shows the change when each input is removed. Driver values do not sum to the score.

## Recorded strain

Strain sums time in weighted heart-rate-reserve zones, then maps the total onto a logarithmic 0–21 scale. The zone thresholds and logarithmic mapping are inherited heuristics.

Each reading represents at most the median observed cadence, capped at one minute. Duplicate timestamps count once. Long gaps contribute no effort. The final reading contributes one cadence interval. Values outside 20–250 bpm are excluded.

A score requires at least 60 recorded minutes and the day's resting HR. That minimum is an availability threshold, not a claim of full-day coverage. Low strain with two recorded hours cannot establish that the other 22 hours were restful. The coverage card reports estimated recorded minutes.

`MAX_HEART_RATE` overrides the age-based default of `208 - 0.7 × USER_AGE`. The default is a population estimate. Using a different maximum changes zone assignments and strain.

## Sleep and sleep balance

Main sleep belongs to the local day when the session ends. The end is reconstructed from its recorded start and `minutesInBed`, including historical records. Elapsed-time arithmetic handles daylight-saving changes. If multiple sessions are marked as main sleep on a wake date, the longest valid session is used. Naps are excluded.

Recovery uses duration relative to your configured need. Four hours asleep in four hours in bed gives 50% sleep performance against an eight-hour target, regardless of efficiency.

Sleep balance sums `minutesAsleep - configured need` over 14 calendar days. Missing nights are excluded. The nights-recorded card shows the denominator. The signed balance is bookkeeping against a target, not a measurement of physiological sleep debt.

## Vital watch

The watch compares recent resting HR, HRV, respiration, and skin-temperature deviation with personal baselines. Recent means the current and previous calendar day. The baseline uses 28 calendar days ending three days before the score date.

Each signal must have 14 baseline observations and a recent reading. At least two eligible signals are required to evaluate the watch. Skin temperature uses your own mean and variation, rather than a fixed zero-centered assumption.

| Level | Meaning |
|---:|---|
| -1 | Learning or missing data. Fewer than two eligible signals. |
| 0 | No corroborated anomaly in the eligible signals. An isolated change can still exist. |
| 1 | At least two signals exceed the directional threshold and the composite reaches 25. |
| 2 | At least two signals exceed the directional threshold and the composite reaches 50. |

Alcohol, travel, training, sensor error, and illness can produce similar changes. The watch has no journal data to distinguish those causes. It cannot diagnose illness or establish that you are healthy.

## Experimental estimates

Fitness age, body age, vitality, activity rhythm, and next-day recovery estimates remain available for exploration.

- Fitness age infers an activity index from strain instead of using the original model's questionnaire. It requires four resting-HR days and four strain days within seven calendar days.
- Body age and vitality combine population associations. Each input requires seven observations within 14 calendar days, and at least three factors must be present. Correlated factors, individual differences, and assumed weights limit interpretation. These outputs do not establish an individual biological age or mortality risk.
- Activity rhythm fits a cosine to recorded hourly steps. Its inferred temperature minimum is not a measured circadian phase. Missing activity can affect the fit. Outputs require at least seven usable days and a detectable rhythm.
- Recovery estimates are reconstructed whenever scoring runs. Backfills can revise historical estimates. The displayed band is a heuristic spread, not a calibrated confidence interval. The comparison chart is not a prospective accuracy evaluation.

There is no established ±5-year accuracy for the age estimates in this implementation.

## Device, time, and version

The scorer reads only `DEVICENAME`. Every dashboard query filters the selected device. Match the dashboard's **Time Zone** with `LOCAL_TZ`. Daily scores are stamped at local midnight. Daily averages in charts use the selected timezone.

Derived measurements carry `model=2`. Dashboard queries exclude older unversioned scores, so old values cannot enter the new baselines or appear beside corrected values. Raw health data is unchanged. The daily cards use explicit missing values to prevent an old score from filling a gap in the latest day. Cards with no readings within 36 hours display no recent data.

The scorer normally recalculates 21 days of intraday strain. For a longer recomputation of data already stored locally:

```bash
docker compose exec compute-metrics python compute_metrics.py --hr-days 365
```

This does not fetch additional Google data. It preserves old unversioned scores in InfluxDB, but the dashboard displays only the new model.

## Provenance

The original NOOP URL, `github.com/NoopApp/noop`, is unavailable. A [recovered source mirror](https://github.com/ParthJadhav/noop) preserves the `StrandAnalytics` package named in this project's attribution. This pass inspected mirror revision [`63f3ed06cc2ff1c3d1e2d0e6828bcfe7387ae521`](https://github.com/ParthJadhav/noop/tree/63f3ed06cc2ff1c3d1e2d0e6828bcfe7387ae521/Packages/StrandAnalytics). The exact revision used for the original Python port is not recorded.

The mirror's `LICENSE` states PolyForm Noncommercial 1.0.0 and requires `Copyright 2026 NoopApp`. That notice and the retrieved license text are included in [NOTICE](../NOTICE) and [licenses](../licenses/NOOP-PolyForm-Noncommercial-1.0.0.txt). The license grants noncommercial use and adaptations; it does not grant commercial use. This is source-available software with a noncommercial restriction.

The current Python implementation is an adaptation, not a matching implementation of the recovered revision:

| Area | Inspected NOOP source | This dashboard |
|---|---|---|
| Recovery | HRV weight 0.55 plus an optional 0.05 skin-temperature term. | Earlier four-input weights, with HRV at 0.60 and no skin-temperature recovery term. |
| Sleep input | The recovery API now takes a composite Rest score; older input was raw efficiency. | Duration divided by your configured sleep target. This changes the input's meaning. |
| Baselines | Production EWMA baseline and absolute-deviation spread; a trailing mean/SD helper also exists. | Trailing mean and sample SD, with a minimum spread. |
| Strain | 0–100 output; duration inferred from the first two samples; dense and sparse sample gates. | 0–21 output; bounded interval integration and a 60-minute recorded-time gate. |
| Sleep balance | Last 14 usable observations. | Last 14 calendar days, with missing nights excluded. |
| Vital watch | Journal-based confounder suppression and a caller-supplied trusted-baseline flag. | No journal; each eligible signal needs its own established baseline. Unknown is explicit. |

These choices are documented local behavior. Tests verify that behavior; they do not establish clinical validity or equivalence to NOOP.

The fetcher and stack descend from [fitbit-grafana](https://github.com/arpanghosh8453/fitbit-grafana). Its existing license remains in `LICENSE`.
