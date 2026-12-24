# Analysis (M3)

Functional-style module for cost, peak hours, saving tips and cost forecast. Results go back to
Node-RED. Integration details remain to be agreed in [interfaces.md](../docs/interfaces.md).

## Session 1 — Setup, energy aggregation and electricity cost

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

### Run tests

From the repository root:

```powershell
python -m unittest discover -s analysis/tests -v
```

To generate simulator readings for manual testing:

```powershell
python simulator/main.py --start 2026-12-01T00:00 --hours 24 --step 2
python simulator/main.py --start 2026-12-01T00:00 --hours 720 --step 15
```

Peak-hour selection, recommendations, forecast calculations, the combined pipeline and
Node-RED/SQLite integration are planned for later sessions. Their provisional settings
are defined centrally in `config.py`.
