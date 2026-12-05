# Local Health Dashboard

A self-hosted health dashboard for **Fitbit / Pixel Watch** devices (including the
Fitbit Air). It pulls your data from the **Google Health API**, stores it in a local
InfluxDB, and renders a Grafana dashboard with WHOOP-style scores on top — Recovery,
Strain, a multi-signal vital watch, personal vital ranges, and a sleep-balance ledger.

Everything runs on your machine. Your health data never leaves it — the only network
calls are read-only pulls from your own Google account.

The daily view puts Recovery, recorded Strain, main sleep, and Vital watch first.
Baseline nights, recorded heart-rate minutes, and sleep coverage show the evidence
behind those scores. Experimental age and forecast cards live in a collapsed row.

![Daily overview with synthetic demonstration data](docs/screenshots/daily-overview.png)

The overview screenshot uses synthetic data. The history screenshot below shows the previous layout.

<details><summary>Sleep breakdown and personal patterns (synthetic data)</summary>

![Sleep breakdown](docs/screenshots/sleep-breakdown.png)

![Personal patterns](docs/screenshots/personal-patterns.png)

</details>

<details><summary>History & Algorithms section</summary>

![History](docs/screenshots/history.png)

</details>

> [!IMPORTANT]
> *Fitbit is a registered trademark of Google LLC. Grafana is a registered trademark of
> Grafana Labs. This is an independent, open-source tool, not affiliated with or endorsed
> by Google LLC or Grafana Labs. The derived scores are wellness estimates, not medical
> advice or diagnosis.*

## What you get

- **Raw metrics** — heart rate (intraday), resting HR, HRV, steps, sleep stages,
  SpO₂, breathing rate, skin temperature, workouts.
- **Recovery (0–100)** — HRV vs your personal baseline, resting HR, sleep duration relative to your target,
  respiration, folded through the WHOOP-style model.
- **Recorded Strain (0–21)** — time-weighted HR-reserve TRIMP. Recording gaps do
  not count as effort. Requires 60 recorded minutes and the day's resting HR.
- **Vital watch** — checks for corroborated changes in resting HR, HRV,
  respiration, and skin temperature. Each of at least two signals needs 14 baseline
  nights and a recent reading. Insufficient data displays as unknown.
- **Personal vital bands** — your own normal range drawn behind resting HR and HRV,
  instead of population cutoffs.
- **7-day trend lines** — every daily metric under History & Algorithms (Recovery,
  Strain, resting HR, HRV, SpO₂, respiration, skin temp, body clock) draws a bold
  moving-average line over the dimmed daily values, so one bad night reads as noise
  rather than a change of direction. The window is the `7` in each panel's
  `MOVING_AVERAGE(...)` query.
- **Sleep debt** — a signed balance against your configured sleep target over 14 calendar days.
  Missing nights are excluded and coverage is displayed.
- **Sleep breakdown** — duration versus your target, efficiency, estimated deep/REM,
  and bedtime/wake variability across recorded nights. Missing stages stay unknown.
- **Personal patterns** — explore how sleep duration and prior-day strain relate to
  HRV and resting HR. Shows paired-day counts, uncertainty ranges, and scatter plots.
  Estimates need 30 pairs across six weeks; training days need 16 recorded HR hours.
- **Experimental comparisons** — Fitness Age, Body Age, Vitality, and reconstructed
  next-day recovery estimates. These are exploratory adaptations with no validated
  individual accuracy interval. Forecast bands show heuristic spread.
- **"Today's read"** — a rule-based plain-language summary regenerated hourly.
- **Body clock** — a cosinor fit over your rest–activity rhythm: activity acrophase,
  estimated temperature minimum, and how far your clock leans vs your own schedule.
  Includes a jet-lag planner: `docker exec compute-metrics python compute_metrics.py
  --plan-shift +6` prints a stepped light/sleep-timing plan (never a supplement).

Baselines are personal and honest: scores cold-start until enough nights exist
(4 prior nights for Recovery, 14 per signal for the vital watch and bands).
Baselines exclude the scored day and use calendar windows. Each device is scored
separately. Read [metric definitions and limits](docs/metrics.md) for formulas,
missing-data behavior, and the inherited source attribution.

## Quickstart

Prerequisites: Docker + Docker Compose, Python 3.10+.

**1. Create a Google OAuth client** at [console.cloud.google.com](https://console.cloud.google.com):
APIs & Services → Credentials → Create OAuth client ID → type **Desktop app**.
Then, under **OAuth consent screen**, add yourself as a user and **publish the app to
production** — apps left in "Testing" status get refresh tokens that expire every
7 days, which silently kills the sync. (Your app stays unverified; you just click
through one warning at sign-in.)

**2. Configure:**

```bash
cp .env.example .env
```

Fill in your Google OAuth credentials and set `USER_AGE`, `USER_SEX`, `LOCAL_TZ`,
and `SLEEP_NEED_HOURS`. Set `MAX_HEART_RATE` if you have a measured value;
otherwise the scorer uses an age-based estimate.

**3. Launch:**

```bash
mkdir -p logs tokens && docker compose up -d
```

Match the dashboard Time Zone with `LOCAL_TZ` and select the device matching
`DEVICENAME`.

**4. Connect:** open **http://localhost:8000** and click **Connect Google Health**.
Your browser runs Google's consent flow; on success a 28-day backfill is queued
automatically. The same page shows token/data health and has re-sync and backfill
buttons whenever you want fresh data.

Then open the dashboard at **http://localhost:3000** (admin / admin) — the InfluxDB
datasource and dashboard are provisioned automatically, and its header links back to
the Connect & Sync page. Data keeps flowing on a schedule (recent data every few
minutes, daily series every few hours; scores recompute hourly).

Headless machine with no browser? `python3 get_google_token.py` on any computer
writes `tokens/fitbit.token`; copy it over.

If InfluxDB fails to start on a permission error: `sudo chown -R 1500:1500 influxdb`.
The `logs`/`tokens` folders must be writable by uid 1000 (the fetcher container user).

## Historical backfill

To pull months of past data, stop the stack, then run the fetcher in bulk mode:

```bash
docker compose stop fitbit-fetch-data
docker compose run --rm -e AUTO_DATE_RANGE=False \
  -e MANUAL_START_DATE=2025-01-01 -e MANUAL_END_DATE=2026-01-01 fitbit-fetch-data
docker compose up -d
```

Split very large ranges into ~1-year chunks. The InfluxDB schema is documented in
[extra/influxdb_schema.md](extra/influxdb_schema.md).

## Vital-watch notifications

No notification rule or contact point is provisioned. To receive notifications,
create a Grafana alert for the latest `IllnessScore.level` with `model='2'` and your
`Device` tag. Use `level >= 2` for a raised watch, set a recent time range, and keep
missing data distinct from level 0. Configure a contact point and notification policy
under Alerting. The watch detects anomalies, not an illness diagnosis.

## Upgrade and verification

The corrected metrics use `model=2`; old scores remain stored but are hidden by the
updated dashboard. Rebuild the scorer with `docker compose up -d --build`. Recovery
and sleep history are recomputed from stored daily records. Strain normally
recomputes the last 21 days. See [metric versions](docs/metrics.md#device-time-and-version)
for a longer rebuild, including the history needed by personal patterns, and [verification commands](docs/verification.md) for the tests.

## Backup

InfluxDB holds the only copy of your data:

```bash
docker exec influxdb influxd backup -portable -db FitbitHealthStats /tmp/backup
docker cp influxdb:/tmp/backup ./influxdb_backups/$(date +%F)
docker exec influxdb rm -r /tmp/backup
```

## Architecture

Three containers plus a scorer:

| Service | Role |
|---|---|
| `fitbit-fetch-data` | Polls the Google Health API v4 (`health.googleapis.com`), writes raw measurements to InfluxDB. Handles pagination, proactive token refresh, and bulk backfill. |
| `compute-metrics` | Recomputes the derived scores hourly from whatever is in InfluxDB (`compute_metrics.py`, stdlib only). |
| `influxdb` | InfluxDB 1.11, bind-mounted to `./influxdb`. |
| `grafana` | Grafana with the datasource + dashboard provisioned from `./provisioning`. |

## Credits & license

- Built on [arpanghosh8453/fitbit-grafana](https://github.com/arpanghosh8453/fitbit-grafana)
  by Arpan Ghosh — the fetcher and stack layout descend from that project (see `LICENSE`).
- The Recovery / Strain / illness-watch / vital-bands / sleep-debt algorithms are
  attributed to [NOOP](https://github.com/ParthJadhav/noop)'s StrandAnalytics, licensed
  **PolyForm Noncommercial 1.0.0** — so this project as a whole is for
  **noncommercial use only**.

The original NOOP repository is unavailable. A recovered source mirror was inspected
and its license and required notice are preserved in [NOTICE](NOTICE) and
[licenses](licenses/NOOP-PolyForm-Noncommercial-1.0.0.txt). See the
[provenance and comparison](docs/metrics.md#provenance) for the pinned revision and
how this dashboard differs.
