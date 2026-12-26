# Analysis (M3)

Functional-style module for cost, peak hours, saving tips and cost forecast. Results go back to
Node-RED through the agreed local HTTP API. See the [API contract](M3_CONFIRMATIONS.md#3-analysis-api-contract).

## Session 1 - Setup, energy aggregation and electricity cost

Requires Python 3.10 or later. The calculation and SQLite modules use only
the standard library. Session 5 adds Flask for the HTTP service.
Complete the [project Python setup](../README.md#python-setup-once-per-checkout)
before running the commands below. The simulator and analysis share the
root `.venv/` environment. All PowerShell commands use its interpreter
directly from the repository root.

| File | Responsibility |
| --- | --- |
| `config.py` | Confirmed simulator settings and proposed analysis defaults |
| `energy.py` | Reading validation, Malaysia-time conversion and energy aggregation |
| `cost.py` | Total, daily and per-appliance electricity cost |
| `tests/fixtures.py` | Reusable sample readings matching the simulator's JSON |
| `tests/test_energy.py` | Input validation, timestamp and aggregation tests |
| `tests/test_cost.py` | Tariff, monetary rounding and cost tests |

### Usage

Run from the repository root. The core consumes the simulator's four-field dictionaries.
Validate the raw readings once and pass the returned immutable readings to the analysis
functions.

```python
from analysis.cost import calculate_cost, calculate_daily_cost
from analysis.energy import calculate_total_energy, get_latest_date, validate_readings

raw_readings = [
    {
        "appliance": "aircon",
        "timestamp": "2026-12-22T12:02:00Z",
        "watts": 1200,
        "energy_kwh": 0.04,
    },
    {
        "appliance": "aircon",
        "timestamp": "2026-12-22T12:04:00Z",
        "watts": 1200,
        "energy_kwh": 0.04,
    },
    {
        "appliance": "aircon",
        "timestamp": "2026-12-22T12:06:00Z",
        "watts": 0,
        "energy_kwh": 0.02,
    },
]

readings = validate_readings(raw_readings)
energy = calculate_total_energy(readings)
latest_date = get_latest_date(readings)

print(energy)  # 0.10 kWh
print(calculate_cost(energy))  # RM0.05
if latest_date is not None:
    print(calculate_daily_cost(readings, latest_date))  # RM0.05
```

### Analysis rules

- Use `energy_kwh` directly, including readings with zero watts and positive interval energy.
- Validate required fields, known appliance identifiers and finite, non-negative
  numbers. Each appliance can report once per timestamp. Use UTC timestamps such as
  `2026-12-22T12:02:00Z` or `2026-12-22T12:02:00.500+00:00`. Fractional seconds
  can contain up to six digits to preserve distinct reading times.
- Convert UTC timestamps to Malaysia time (UTC+8) and use the latest simulated date.
  Allocate each interval to the reading timestamp's local hour and day, including midnight.
  Pass a `date` to `filter_by_date` and `calculate_daily_cost`. A `datetime` raises
  `ValueError` so a mistaken time component cannot silently produce a zero bill.
- Use decimal arithmetic. Round cost totals to two decimal places using half-up rounding.
  Rounded per-appliance costs can differ slightly when summed versus rounding the household
  total once.
- Use a configurable demonstration tariff of RM0.50/kWh. This is an illustrative flat
  rate and does not represent an official electricity bill. Pass a different tariff to a
  cost function if needed.
- Empty input returns zero totals and empty groupings. The latest date is `None` when
  no readings exist.
- Calculations use pure functions, immutable validated readings, `map`, `filter`,
  `reduce` and a shared higher-order aggregation function. They have no database or HTTP
  dependency.

### Check simulated readings

Run the merged simulator from the repository root. The first command prints
readings locally. The second sends them to Node-RED. Run one at a time and
press Ctrl+C to stop. Before using Node-RED, disable the fake readings and
start the agreed intake flow with an isolated demo database.

```powershell
.\.venv\Scripts\python.exe simulator/main.py --print --start 2026-12-25T17:30 --past-days 30
.\.venv\Scripts\python.exe simulator/main.py --start 2026-12-25T17:30 --past-days 30
```

The default preload has 14,400 readings for 30 complete days and 355 for
the current day through 17:30 MYT. All 14,755 arrive in historical mode.
Only the 30 complete days count towards the forecast. The first five live
readings arrive at simulated 17:32. At midnight the daily total starts again
with the 00:00 reading, so the first displayed cost may exceed RM0.00.
See [M1's handoff](../simulator/M1_HANDOFF.md) for the demo sequence.

## Session 2 - Peak hours, saving tips and forecasting

| File | Responsibility |
| --- | --- |
| `peak_hours.py` | Select the highest-consumption hour on a simulated day |
| `saving_tips.py` | Produce one rule-based recommendation from appliance energy shares |
| `forecast.py` | Estimate the next 30 days of cost from complete historical days |
| `tests/test_peak_hours.py` | Hour grouping, peak ties and empty or zero usage |
| `tests/test_saving_tips.py` | Appliance recommendations, thresholds and empty or zero usage |
| `tests/test_forecast.py` | Historical coverage, transition days, tariff and rounding |

### Usage

Continue from the validated `readings` in the Session 1 example.

```python
from analysis.energy import filter_by_date
from analysis.forecast import calculate_forecast
from analysis.peak_hours import identify_peak_hour
from analysis.saving_tips import generate_saving_tip

today = filter_by_date(readings, latest_date) if latest_date is not None else ()
print(identify_peak_hour(today))  # 20:00
print(generate_saving_tip(today))  # Air conditioner recommendation
print(calculate_forecast(readings))  # None: insufficient historical data
```

Pass a different tariff to both `calculate_cost` and `calculate_forecast` if needed,
or change the shared demonstration rate in `config.py` and restart Python.

### Analysis rules

- Supply only the latest simulated day's validated readings to peak-hour selection
  and saving tips. Use the existing date helpers to select that day.
- Peak hour is the hour with the highest total kWh across all appliances. Ties
  select the earliest hour. Empty or zero energy has no peak (`"N/A"`).
- A saving tip uses the highest-consuming appliance's share of household energy.
  At or above `HIGH_USAGE_SHARE` (default 0.50), return its specific recommendation.
  If equal, use the configured appliance order. Otherwise return a general tip.
  Empty data and zero consumption have dedicated messages.
- Forecasting examines the preceding `HISTORY_DAYS` (30) MYT calendar days.
  The latest date is excluded, even if it has a full set of readings.
  Every eligible day must contain all five appliances at every expected timestamp.
  A historical day starts at midnight and has 96 batches. A live day has 720
  batches and may start less than two minutes after midnight.
- A transition day has historical 15-minute steps, a potentially shorter final
  historical step and two-minute live steps. When the exact simulated start
  is unavailable, M3 infers the cadence and excludes ambiguous early gaps.
  The four stored fields alone cannot distinguish every missing batch from
  a legitimate transition. Verify delivery with M1 and M2 during integration.
- Include complete zero-use days. Return `None` with fewer than
  `MIN_FORECAST_HISTORY_DAYS` (7) complete days. Otherwise multiply average daily
  kWh by `FORECAST_DAYS` (30) and the tariff, rounding the resulting cost once
  with the existing cost helper. An average of 8 kWh/day at RM0.50/kWh forecasts
  RM120.00.
- The tariff, threshold, tie rule and minimum number of historical days are
  configurable or provisional demonstration decisions from the confirmation plan.

### Custom live start

For a known custom run, pass the exact simulated start with its timezone
to validate the schedule. For example, if M1 used `--start 2026-12-25T00:04`,
the interval from midnight to 00:04 is legitimate. A run starting at 00:00
would require a 00:02 batch. Only supply this argument for readings from
the matching run. SQLite does not store this setting.

```python
from datetime import datetime
from analysis.config import MALAYSIA_TIME

start = datetime(2026, 12, 25, 0, 4, tzinfo=MALAYSIA_TIME)
forecast = calculate_forecast(readings, live_start=start)
```

## Session 3 - Combined analysis result

| File | Responsibility |
| --- | --- |
| `pipeline.py` | Validate once and compose the existing calculations into one dashboard result |
| `tests/test_pipeline.py` | Response contract, error handling, tariff and weekday/weekend regression tests |

### Usage

Use the raw dictionaries from the Session 1 example. The pipeline performs
validation internally and needs no database or HTTP service.

```python
import json
from analysis.pipeline import analyze_readings

result = analyze_readings(raw_readings)
print(json.dumps(result))
```

The response for that example is JSON-compatible.

```json
{
  "cost": 0.05,
  "peakHour": "20:00",
  "tip": "Your air conditioner accounts for 100.0% of today's energy usage. Consider reducing its operating time.",
  "forecast": null
}
```

- Cost, peak hour and tip all use the latest simulated MYT date. The forecast
  uses the complete historical days from the full reading window, with equal
  weight for weekdays and weekends.
- Change the demonstration tariff in `config.py` and restart Python, or
  pass `tariff=Decimal("0.75")` (from `decimal`) to `analyze_readings` for
  one call. Both monetary fields use the same rate.
- Pass `live_start=start` with the matching timezone-aware start when known,
  as in Session 2. Leave this argument unset when the start is unavailable.
- Monetary calculations retain decimal arithmetic until conversion to JSON
  numbers. A zero bill or zero forecast is a valid number. Insufficient
  complete history returns `None` (`null` in JSON).
- Empty input returns zero cost, `N/A` peak hour, the no-data tip and a null
  forecast. Invalid readings and settings raise errors instead of returning
  an apparently successful zero bill.

## Session 4 - Read-only SQLite integration

| File | Responsibility |
| --- | --- |
| `config.py` | Repository-relative default database path |
| `data_loader.py` | Read the required analysis window from SQLite |
| `tests/database_fixtures.py` | Reusable temporary databases built from M4's schema |
| `tests/test_data_loader.py` | Read-only access, date boundaries, snapshots and failure handling |
| `tests/test_integration.py` | Database-to-result checks using the combined pipeline |

### Usage

Once Node-RED has created and populated the shared database, run this from
the repository root. The loader and pipeline remain separate functions.

```python
import json
from analysis.data_loader import load_readings
from analysis.pipeline import analyze_readings

result = analyze_readings(load_readings())
print(json.dumps(result))
```

The default `DATABASE_PATH` in `config.py` points to `node-red/readings.db`,
independent of the launch directory. Pass an explicit path for a different
database; relative overrides are resolved against the current directory.
For example, `load_readings("database/test.db")` reads an existing test file.
Pass optional tariff and `live_start` settings to `analyze_readings` as before.

### Database rules

- Node-RED is the only production writer. M3 opens the existing database
  through a SQLite file URI with `mode=ro`. It never creates the database,
  changes the schema or deletes readings.
- A single read transaction determines the latest simulated date in MYT
  and loads that day plus the preceding 30 calendar days. The SQL query
  uses UTC boundaries, including the lower boundary and excluding the next
  day's midnight. Stored timestamps must follow the shared ISO 8601 UTC
  format; fractional seconds at a day boundary are preserved.
- The loader selects the four agreed columns and returns raw dictionaries.
  Validation, cost, peak hour, tips and forecast remain in the pure pipeline.
- An empty existing `readings` table returns an empty list, producing the
  documented empty result. Missing files, unreadable databases, missing
  tables and incompatible columns raise `DataLoadError` with file context.
  Do not substitute empty readings on failure. Invalid reading data still
  raises a validation error in the pipeline.
- The database connection closes after each request, including failures.
  Integration tests use only temporary databases created from
  `database/schema.sql`, so Node-RED need not be running to execute them.

Run the Session 4 tests alone from the repository root.

```powershell
.\.venv\Scripts\python.exe -B -m unittest analysis.tests.test_data_loader analysis.tests.test_integration -v
```

## Session 5 - Flask analysis API (Phase 9)

| File | Responsibility |
| --- | --- |
| `app.py` | Local GET endpoint, JSON responses and HTTP error handling |
| `requirements.txt` | Flask dependency for the HTTP service and its tests |
| `tests/test_app.py` | API contract and database integration tests |

### Install and start

Complete the [one-time Python setup](../README.md#python-setup-once-per-checkout)
to create the project environment and install Flask from
`analysis/requirements.txt`. The shared setup avoids relying on whichever
Python installation is first on the system PATH.

From the repository root, start the API:

```powershell
.\.venv\Scripts\python.exe -m analysis.app
```

Select that same interpreter in VS Code. There is no need to activate
the environment to run these explicit interpreter commands.

The built-in Flask server is bound to `127.0.0.1:5000` for the local demo.
Keep this terminal running and use a second terminal to request the result.

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:5000/analysis'
```

Start Node-RED and populate the agreed `node-red/readings.db` before checking
live results. The API can start independently of Node-RED. A missing database
returns HTTP 503 until the database is available. `create_app(database_path)`
also accepts an existing isolated database path for automated tests.

### Response contract

Each GET loads a fresh read-only snapshot and calls the existing analysis
pipeline. The API does not change tariff settings, store data or calculate
alerts. M2 polls every 10 real seconds with a five-second timeout and skips
overlapping requests.

An example HTTP 200 response for an existing empty readings table is:

```json
{
  "cost": 0.0,
  "peakHour": "N/A",
  "tip": "No energy usage data available yet.",
  "forecast": null
}
```

| HTTP status | Meaning | JSON body |
| --- | --- | --- |
| `200` | Successful analysis, including empty data | Four agreed result fields |
| `503` | SQLite database unavailable or unreadable | `{"error": "Analysis database unavailable"}` |
| `500` | Unexpected analysis or response failure | `{"error": "Internal analysis error"}` |

Valid zero usage produces numeric zero cost and (with sufficient complete
history) numeric zero forecast. Error bodies contain no internal paths or
tracebacks; diagnostic details are logged by Flask. SQLite's lock wait is
limited to two seconds to leave time for responding within M2's timeout.
The overall response time also depends on database and machine workload.

The Node-RED poller must forward successful results to `Analysis in` and
handle availability separately using M2's confirmed flow contract. The
shared flow and dashboard wiring landed in
[PR #19](https://github.com/GSheng05/energy-usage-monitoring/pull/19).
Phase 10B verifies the complete deployed system.

### Test the service

```powershell
.\.venv\Scripts\python.exe -B -m unittest analysis.tests.test_app -v
```

Using M1's seed-0 simulator (25 December 2026, 17:30 MYT), a temporary
database of 14,755 readings produced matching direct-pipeline and HTTP
results. Three local GET requests took 0.495-0.737 seconds; an exclusive
database lock returned HTTP 503 in 3.203 seconds, and the next successful
GET took 0.545 seconds after releasing the lock. These are measured demo
results, not guaranteed timings for every data volume or machine.

## Session 5 - Standalone Node-RED integration (Phase 10A)

The [Flask polling integration test](../node-red/tests/test_flask_integration.py)
uses M2's exported analysis polling tab and existing runtime test harness.
The Phase 10A.1 revision builds on
[PR #20](https://github.com/GSheng05/energy-usage-monitoring/pull/20),
retaining its feature-based node and diagnostic identifiers, direct-check
header and runtime naming. Reciprocal result and status receiver links
are derived from the shared test harness rather than repeated IDs.
It starts a real Flask HTTP service on port 5000 with a temporary SQLite
database made from M4's schema, and a temporary Node-RED runtime on a free
local port. The test adds receivers and Debug nodes to the isolated flow
copy; it does not edit the shared flow, standalone export or live database.

Complete the one-time Python setup, install the project's Node-RED
dependencies (Node.js 22.9+; see the [Node-RED testing guide](../node-red/README.md)),
and stop any existing Flask service on port
5000 with Ctrl+C in its terminal. From the repository root:

```powershell
npm --prefix node-red ci
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_flask_integration.py -v
```

The test takes about two minutes because it keeps the actual 10-second
polling interval and five-second timeout. It starts and stops its own
services; do not run `python -m analysis.app` at the same time.
It compares the four analysis fields against both the direct calculation
and real HTTP GET, checks the independent availability and diagnostic
outputs, and prints the measured intervals, response times and timeout.
It covers empty and incomplete data, numeric zero forecast, missing
database, HTTP 500, malformed JSON, overlapping triggers, connection failure
and recovery. The unexpected error, malformed response and slow response
are injected only in the test's Flask instance.

Keep the normal Python-only regression suite independent of Node-RED.
The standalone test does not verify dashboard rendering or real simulator intake.

## Session 5 - Shared runtime integration (Phase 10B)

The [shared integration test](../node-red/tests/test_shared_flask_integration.py)
uses M1's simulator, M2's integrated `node-red/flows.json`, a temporary SQLite
database and the real Flask service. It reuses M2's existing system test
harness with its production poll interval enabled. The harness disables the
manual sample injector in the test copy, captures the four widget inputs,
and observes real data, availability and diagnostic messages separately.
No production flows, database or analysis API contract are changed.

Once local-only runtime testing is available, run from the repository root
with the existing project virtual environment and installed Node-RED packages:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_shared_flask_integration.py -v
```

The test starts both services on free local ports and covers historical
preload, first live batch, replay, midnight rollover, weekend consumption,
sparse/empty/zero data, HTTP failure scenarios, continued live monitoring
and automatic recovery. It checks the dashboard route and widget inputs;
a visual browser check is a separate demo task.

The new scenario is implemented. The partial runtime run passed startup,
but the full run was interrupted by an external network restriction.
Independent offline checks passed for the real simulator data, SQLite and
Flask test client. See [handoff.md](handoff.md#phase-10b---shared-system)
for measured results and the outstanding live verification.

## Run tests

Run the full analysis suite and simulator regression suite from the
repository root after completing the Python setup.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s analysis/tests -v
.\.venv\Scripts\python.exe -B -m unittest discover -s simulator/tests -t simulator
```

The Flask service and standalone polling integration are locally verified.
The Phase 10B test is implemented, with final live verification pending. See
[M3_IMPLEMENTATION_PLAN.md](M3_IMPLEMENTATION_PLAN.md).
