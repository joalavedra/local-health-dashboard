# Metric definitions and limits

The default dashboard shows ten panels for the daily read, overnight physiology, and workout patterns. Coverage, sleep detail, personal associations, history, and experiments are in collapsed sections. Stored health history is retained. These scores are local adaptations. They do not reproduce the proprietary WHOOP algorithms.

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

Main sleep belongs to the local day when the session ends. New Google sessions retain their explicit end time. Older records use the recorded start plus `minutesInBed`. Google's main-sleep flag takes priority over the longest-session fallback. Elapsed-time arithmetic handles daylight-saving changes. If multiple sessions are marked as main sleep on a wake date, the longest valid session is used. Naps are excluded.

Recovery uses duration relative to your configured need. Four hours asleep in four hours in bed gives 50% sleep performance against an eight-hour target, regardless of efficiency.

Sleep balance sums `minutesAsleep - configured need` over 14 calendar days. Missing nights are excluded. The nights-recorded card shows the denominator. The signed balance is bookkeeping against a target, not a measurement of physiological sleep debt.

## Sleep breakdown

The sleep section explains each component separately. It adds no composite sleep score and does not change recovery's duration input.

| Component | Calculation | Missing data |
|---|---|---|
| Duration target met | Time asleep divided by `SLEEP_NEED_HOURS`, capped at 100%. | Unknown when main sleep is missing. |
| Efficiency | Time asleep divided by time in bed. | Invalid or absent sessions are excluded. |
| Deep and REM | The device's stage totals, in minutes. | Missing or inconsistent stage totals stay unknown. |
| Deep + REM share | Deep plus REM divided by time asleep. | Requires both stage totals. No clinical cutoff is applied. |
| Bedtime and wake variability | Circular standard deviation of each clock time, in minutes, over 14 calendar nights. | Requires seven main sleeps and a stable circular center. |

Circular statistics treat 23:54 and 00:06 as nearby times. The schedule card shows how many recorded nights support the result. A smaller standard deviation describes a steadier schedule, not necessarily a healthier one.

The fetcher marks newly recorded sessions with `hasDetailedStages`. Generic asleep/awake sessions do not provide deep or REM measurements. An explicit false flag overrides old stage fields retained by InfluxDB. Legacy all-zero deep/REM totals without that flag are ambiguous and displayed as unknown. Other legacy stage totals remain device estimates. A recorded zero in a known detailed session is preserved.

`SleepBreakdown` stores the numeric components and schedule count. Unavailable numeric components use `-1`, mapped to **Unavailable** by Grafana. `SleepRead` stores the explanation for the latest scored day. Consumer sleep-stage estimates do not establish how restored you are.

## Personal patterns

Four relationships are selected in advance:

| Predictor | Outcome date | Outcomes |
|---|---|---|
| Main sleep duration, indexed by local wake date | The same wake date | HRV and resting HR. |
| Recorded strain | The following calendar date | HRV and resting HR. |

The provider's daily HRV and resting-HR values are used. These are associations with daily readings, not precisely timed before-and-after measurements. Missing dates are never paired with the next available observation. Recovery is excluded as an outcome because its formula already includes sleep.

For each outcome day, subtract the median of the previous 14 calendar days. At least seven prior outcome readings are required. This compares readings with their recent personal level instead of correlating two long-term trends. Each relationship uses up to 90 calendar outcome dates ending on the latest scored day. Every training predictor day must have at least 960 estimated recorded HR minutes. This 16-hour gate reduces the chance of mistaking an unrecorded day for low training load; it does not prove complete coverage.

An estimate requires at least 30 eligible pairs across six ISO calendar weeks. The predictor's interquartile range must be at least 0.5 hours for sleep or two points for strain. A constant outcome or insufficient variation produces no estimate.

The slope describes the association per additional hour of sleep or strain point. Uncertainty uses 1,000 deterministic bootstrap resamples of whole ISO-week blocks. The middle 95% of fitted slopes is displayed as an approximate range. Whole-week sampling preserves some within-week dependence. Baseline estimates are held fixed, calendar weeks remain dependent, and missing records can bias results. The ranges are exploratory and per relationship, not simultaneous guarantees across the four comparisons. There are no p-values, significance labels, automatic lag searches, or causal claims.

A range spanning zero has uncertain direction. A range excluding zero still cannot establish that sleep or training caused the outcome. Illness, work schedules, travel, and other factors may explain the association.

`PersonalPattern` stores counts, the formatted association and range, and the withholding reason. `PersonalPatternPair` stores the eligible paired days for the scatter plots. Withheld estimates explicitly replace old values; corrected or deleted source records clear former pairs. Scatter plots show recorded pairs even before enough history exists for an estimate.

Saved HR coverage outside the current recomputation window is retained alongside historical strain. To analyze longer stored history immediately, run:

```bash
docker compose exec compute-metrics python compute_metrics.py --hr-days 100
```

This only uses records already in InfluxDB. If fewer eligible records exist, the table shows **Building history** with the current paired-day and week counts.

## Overnight HRV and breathing

Google's `heart-rate-variability` endpoint supplies timestamped RMSSD samples. `respiratory-rate-sleep-summary` supplies whole-sleep and optional stage summaries. Both use the existing read-only health scopes. These endpoints are separate from the daily HRV and breathing records used for recovery.

Samples are matched to the actual main-sleep interval, indexed by local wake date. The daily summary records the sample count, median RMSSD, interquartile range, and sampled five-minute slots. Slot occupancy describes sampling density, not sensor uptime or clinical confidence. The half-night change needs six samples and at least half the expected slots in each half. Missing intervals contribute no measurements. The plot breaks after gaps of ten minutes.

A breathing summary must have its timestamp within the main-sleep interval, including the end. Multiple matching summaries are ambiguous and withheld. Stage means, standard deviation, and provider signal-to-noise remain separate values. No quality cutoff is invented. Stage means do not describe a continuous breathing trace.

`HRV Samples` retains optional SDNN, LF power, and HF power separately from RMSSD. No LF/HF stress interpretation is calculated. `Sleep Breathing` retains stage means and available quality metadata. Optional raw fields use `-999` to clear values when a provider correction removes a field. Consumers must exclude that sentinel.

`OvernightSummary` stores 31 calendar days of summaries per recomputation. Most missing values use `-1`; signal-to-noise uses `-999`, because negative signal-to-noise is allowed. `OvernightRead` and `OvernightTrace` describe the main sleep ending today. Missing data today never substitutes yesterday's trace. The trace is a replaceable snapshot; raw samples and daily summaries retain history.

## Workout recovery patterns

Google exercise history is fetched for every date in startup, backfill, and scheduled windows. `Workouts` stores stable IDs, canonical sport, start and end times, elapsed and active duration in seconds, and available summary fields. Provider distance in millimeters is converted to meters. `ExerciseSync` records completed calendar-date fetches, including empty dates. Today remains incomplete until a later fetch. Failed or invalid imports do not establish an empty day. A new successful fetch replaces the workout set for that date, so deleted provider workouts cannot continue to influence patterns.

The comparison follows NOOP's activity recovery windows, with independent HRV and resting-HR outcomes instead of a composite recovery score. It uses 90 calendar days. Each outcome is adjusted by its own prior 14-day median, with at least seven prior readings. The displayed difference is the median adjusted outcome after that sport minus the median adjusted outcome on comparison days.

A comparison day has no logged workouts on that date or the previous three dates. Each of those dates needs completed exercise sync and at least 16 recorded HR hours. This describes days without logged workouts, not proof of rest. Follow-up dates are D+1, D+2, and D+3 after the workout's local end date. Another workout censors the follow-up from that date. A workout in the previous three dates also excludes the session. Multiple sports on one date are excluded, and repeated sessions of one sport count as one workout day.

Each sport, vital, and follow-up needs five eligible workout days across three ISO weeks, plus seven comparison days across three ISO weeks. Counts remain visible when an estimate is withheld. The thresholds are conservative display rules, not validated statistical confidence. Each follow-up has its own cohort; the table does not infer a time to recovery. The default table shows D+1. D+2 and D+3 are available in the collapsed workout follow-up section. Sleep, illness, training intensity, and other habits may explain the observed differences. A positive HRV difference and a positive resting-HR difference have different interpretations.

`WorkoutPattern` stores counts, descriptive differences, and withholding reasons. Missing estimates use `-999` and display **Not estimated**. Removed sports receive explicit withheld snapshots. These patterns do not change the existing recovery score.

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
| Sleep input | The recovery API now takes a composite Rest score; older input was raw efficiency. | Recovery uses duration divided by your configured target. The separate sleep breakdown shows efficiency, estimated stages, and circular schedule variability. |
| Baselines | Production EWMA baseline and absolute-deviation spread; a trailing mean/SD helper also exists. | Trailing mean and sample SD, with a minimum spread. |
| Strain | 0–100 output; duration inferred from the first two samples; dense and sparse sample gates. | 0–21 output; bounded interval integration and a 60-minute recorded-time gate. |
| Sleep balance | Last 14 usable observations. | Last 14 calendar days, with missing nights excluded. |
| Personal patterns | Pearson/OLS with approximate p-values and flexible lag comparisons. | Four fixed comparisons, recent-baseline adjustment, coverage and variation gates, and approximate weekly-bootstrap ranges. |
| Workout patterns | Per-sport composite recovery versus untouched days and averaged recovery trajectory. | Baseline-adjusted HRV and resting HR, sync and wear-coverage gates, censored follow-up, and descriptive differences with counts. No recovery-time estimate. |
| Vital watch | Journal-based confounder suppression and a caller-supplied trusted-baseline flag. | No journal; each eligible signal needs its own established baseline. Unknown is explicit. |

These choices are documented local behavior. Tests verify that behavior; they do not establish clinical validity or equivalence to NOOP.

The fetcher and stack descend from [fitbit-grafana](https://github.com/arpanghosh8453/fitbit-grafana). Its existing license remains in `LICENSE`.
