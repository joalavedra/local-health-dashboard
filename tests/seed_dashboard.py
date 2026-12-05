"""Synthetic browser fixture. Use only a disposable InfluxDB at localhost:18086."""
import contextlib
from datetime import datetime, timedelta
import io
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compute_metrics as m

m.INFLUX = 'http://localhost:18086'
m.DEVICE = 'Demo_Tracker'
m.LOCAL_TZ = 'Europe/Madrid'
m.query('CREATE DATABASE "FitbitHealthStats"')
today = datetime.now(ZoneInfo(m.LOCAL_TZ)).replace(hour=0, minute=0, second=0, microsecond=0)
lines = []
for i in range(110):
    day = today - timedelta(days=i)
    ts = int(day.timestamp())
    after_workout = (i + 1) % 10 == 8
    lines.extend([
        f'HRV,Device=Demo_Tracker dailyRmssd={45 if after_workout else 50} {ts}',
        f'RestingHR,Device=Demo_Tracker value={62 if after_workout else 60} {ts}',
        f'BreathingRate,Device=Demo_Tracker value=14 {ts}',
        f'Sleep\\ Summary,Device=Demo_Tracker,isMainSleep=True minutesAsleep=450,minutesInBed=480,minutesDeep=60,minutesREM=90,hasDetailedStages=true {ts-7200}',
        f'MetricQuality,Device=Demo_Tracker,model=2 hr_minutes=1440 {ts}',
        f'ExerciseSync,Device=Demo_Tracker complete=1i,batch_s=123 {ts}',
    ])
    if i % 10 == 8:
        lines.append(f'Workouts,Device=Demo_Tracker,sport=RUNNING,workout_id=run{i} end_s={ts+7200},batch_s=123,duration_s=3600,distance_m=5000 {ts+3600}')
    # Full-day samples preserve the existing coverage contract when main recomputes strain.
    if i <= 21:
        lines.extend(f'HeartRate_Intraday,Device=Demo_Tracker value=65 {ts+k*60}' for k in range(1440))
for i in range(96):
    if 20 <= i < 27:  # A visible gap must not be joined into a measured trend.
        continue
    lines.append(f'HRV\\ Samples,Device=Demo_Tracker rmssd_ms={40+i%12} {int(today.timestamp())-7200+i*300}')
lines.append(f'Sleep\\ Breathing,Device=Demo_Tracker full_brpm=14,deep_brpm=13.2,light_brpm=14.1,rem_brpm=15,full_sd=1.2,full_snr=5 {int(today.timestamp())-7200}')
m.write_points(lines)
with contextlib.redirect_stdout(io.StringIO()):
    m.main()
m.DEVICE = 'Thin_Tracker'
with contextlib.redirect_stdout(io.StringIO()):
    m.main()
print('Synthetic Demo_Tracker and empty Thin_Tracker ready on port 18086.')
