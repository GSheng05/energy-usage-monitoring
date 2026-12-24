# Analysis (M3)

Functional-style module for cost, peak hours, saving tips and cost forecast. Results go back to
Node-RED. Integration details remain to be agreed in [interfaces.md](../docs/interfaces.md).

## Session 1 - Setup, energy aggregation and electricity cost

Requires Python 3.10 or later. No third-party packages are required.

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
python simulator/main.py --print --start 2026-12-25T17:30 --past-days 30
python simulator/main.py --start 2026-12-25T17:30 --past-days 30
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

## Run tests

Run the full analysis suite from the repository root.

```powershell
python -B -m unittest discover -s analysis/tests -v
```

The combined pipeline, SQLite loader and Node-RED/HTTP integration remain planned
for later sessions. See [M3_IMPLEMENTATION_PLAN.md](M3_IMPLEMENTATION_PLAN.md).
