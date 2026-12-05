# Verify the metrics

The tests use Python's standard library. Integration tests create and delete their own temporary databases. They do not use Google credentials or personal health records.

## Run local regression checks

```bash
python3 -m unittest discover -s tests -v
```

Without `HEALTH_TEST_INFLUX_URL`, the InfluxDB integration tests are skipped.

## Run the full pipeline against InfluxDB

1. Start an isolated instance:

```bash
docker run --rm -d --name health-metrics-test -p 127.0.0.1:18086:8086 influxdb:1.11
```

2. Wait until the database responds:

```bash
docker exec health-metrics-test influx -execute 'SHOW DATABASES'
```

3. Run all checks:

```bash
HEALTH_TEST_INFLUX_URL=http://localhost:18086 python3 -m unittest discover -s tests -v
```

4. Stop the test instance:

```bash
docker stop health-metrics-test
```

The pipeline test writes synthetic readings for two devices across 32 days. It verifies isolation, missing current HRV, wake-date sleep attribution, coverage fields, repeatable writes, and recovery after a new reading arrives. The unit checks cover recording gaps, sample frequency, duplicate timestamps, cold starts, calendar windows, daylight-saving changes, and corroborated anomalies.

The dashboard checks cover device and model filters, missing-value cards, the unknown vital-watch state, unique panel IDs, and panel overlap. GitHub Actions runs the suite against InfluxDB 1.11 on Python 3.10.

These checks establish software behavior. They do not establish clinical validity or forecast accuracy.
