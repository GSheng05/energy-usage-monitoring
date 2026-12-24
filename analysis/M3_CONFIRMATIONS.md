# M3 — Analysis Module: Confirmation Checklist

Prepared by M3 (Phing Hong) for team review, 24 December 2026.

**Status:** Proposed decisions. Please confirm or suggest changes before integration. Standalone analysis development can proceed using the current interface and configurable settings.

## 1. Existing interface to retain

- Input endpoint: `POST http://localhost:1880/readings` with one JSON reading or a list.
- Reading fields:

  ```json
  {
    "appliance": "aircon",
    "timestamp": "2026-12-22T12:02:00Z",
    "watts": 1200,
    "energy_kwh": 0.04
  }
  ```

- Appliance identifiers: `fridge`, `aircon`, `lights`, `washing_machine`, `kettle`.
- Sum `energy_kwh`, which represents energy since the previous reading. Use `watts` for instantaneous power only.
- Store timestamps in UTC and convert to Malaysia time (UTC+8) for analysis.
- Use the latest simulated timestamp as the reference time.
- SQLite currently uses one `readings` table with the four fields above and a composite primary key on `(timestamp, appliance)`.

These conventions are implemented or documented in the repository, but the shared interface is still marked as proposed.

## 2. Items to confirm

### M1 — Simulator

| Confirm | Proposed decision / question |
| --- | --- |
| [x] Reading format | Keep the four fields and five appliance identifiers above. |
| [x] Live timing | 1 real second = 1 simulated minute. Send readings every 2 simulated minutes. |
| [x] Historical data | Preload 30 complete simulated days, with readings every 15 simulated minutes per appliance. |
| [x] History-to-live transition | Start the live stream without missing or counting the same energy interval twice. Confirm how initial zero-energy readings and day boundaries are handled. |
| [x] Coverage | Confirm that all five appliances report regularly, including when off, so M3 can detect incomplete days. |

**M1 reply (Jason, 24 December 2026):**

| Item | Answer |
| --- | --- |
| Reading format | Yes, the four fields and five appliance names. |
| Live timing | Yes, readings every 2 simulated minutes. |
| Historical data | Yes, 30 full days, with readings every 15 simulated minutes. |
| History-to-live transition | Yes, no gap or double counting. The same simulator carries on from the last past reading, so only the very first reading has zero energy. For day boundaries, count each reading's energy on the Malaysia-time day of its timestamp, as proposed. A 00:00 reading therefore counts towards the new day. |
| Coverage | Yes, all five appliances report even when off, with `watts` at 0. |

Live timing, historical data and the transition are agreed but not built yet.

### M2 — Node-RED

| Confirm | Proposed decision / question |
| --- | --- |
| [ ] Language and transport | M3 uses functional Python and Flask. Node-RED calls a local HTTP API. |
| [ ] Endpoint | `GET http://127.0.0.1:5000/analysis`, assuming all services run on one machine. |
| [ ] Refresh interval | Request every 10 real seconds initially. Adjust if needed. |
| [ ] Flow ownership | M2 implements the HTTP Request flow and routes successful results to M4's existing `Analysis in` link. |
| [ ] Failure handling | Check HTTP status, display an unavailable status and retry on the next scheduled request. |
| [ ] Alerts | M2 owns real-time threshold alerts; M3 generates historical consumption insights and saving tips. |
| [ ] Test data | Disable automatic fake readings before the actual simulator runs. Coordinate clearing old test data from the demo database. |

### M4 — Database and dashboard

| Confirm | Proposed decision / question |
| --- | --- |
| [x] SQLite access | Allow M3 to read the existing database directly in read-only mode. |
| [x] Database location | Confirm the resolved path of `readings.db` (possibly `node-red/readings.db`), and confirm that M3 runs on the same machine. |
| [x] Schema | Keep the existing `readings(appliance, timestamp, watts, energy_kwh)` table. |
| [x] Billing period | Display accumulated cost for the current simulated day and a separate next-30-day cost forecast. |
| [x] Peak hour | Highest total hourly kWh within the current simulated day, formatted as HH:00 MYT. |
| [x] Boundary handling | Assign interval energy to the reading timestamp's local hour/day, matching the current dashboard date query. This approximates consumption near hour/day boundaries. |
| [x] Output format | Preserve `cost`, `peakHour` and `tip`; add `forecast`. |
| [x] Forecast widget | Add a widget labelled Estimated 30-day cost (RM), and extend `Split analysis` to handle `forecast`. |
| [x] Empty / unavailable data | Display N/A for unavailable peak hour and forecast. Keep the zero-cost result distinguishable from a service error. |

**M4 reply (Doris, 24 December 2026):**

| Item | Answer |
| --- | --- |
| SQLite access | Yes, M3 can read the database directly in read-only mode. Only Node-RED writes to it. |
| Database location | `node-red/readings.db`, with Node-RED started by `npm start` from the `node-red/` folder. M3 runs on the same machine. Please keep the path as a setting. |
| Schema | Yes, keep the `readings` table as it is in `database/schema.sql`. |
| Billing period | Yes, show the cost so far for the current simulated day, and a separate 30-day forecast. |
| Peak hour | Yes, the hour with the highest total kWh in the current simulated day, in Malaysia time. |
| Boundary handling | Yes, use the Malaysia-time hour and day of each reading's timestamp. The dashboard's daily kWh already uses the same day rule. |
| Output format | Yes, keep `cost`, `peakHour` and `tip`, and add `forecast`. |
| Forecast widget | Yes, I will add "Estimated 30-day cost (RM)" and update `Split analysis`. Not built yet. |
| Empty / unavailable data | Yes, show N/A for a missing peak hour or forecast. If the analysis service is down, show "Unavailable" instead of RM 0.00. M2's flow needs to pass that status to the dashboard. Not built yet. |

### M3 — Analysis

| Confirm | Proposed decision |
| --- | --- |
| [ ] Programming paradigm | Use pure Python functions, immutable inputs, higher-order functions and function composition for the core calculations. Keep SQLite and HTTP operations separate. |
| [ ] Tariff | Use a configurable illustrative flat rate of RM0.50/kWh for the demo, unless the team chooses a verified real tariff. This is an example rate, not an official electricity tariff. |
| [ ] Billing / analysis time | Use the latest simulated day in Malaysia time; do not use the real system clock for consumption periods. |
| [ ] Forecast | Use average daily energy from up to 30 complete previous simulated days to estimate the next 30 days. Confirm the minimum history requirement (proposed: 7 complete days). |
| [ ] Saving tips | Return a single prioritised, rule-based recommendation grounded in the five supported appliances and actual consumption patterns. |
| [ ] Validation and tests | Use Python `unittest`. Handle invalid readings, zero consumption, incomplete days, duplicate records and unavailable data. |
| [ ] Dependencies | Use the Python standard library for the analysis core and Flask only for HTTP integration. |

## 3. Proposed analysis API contract

```http
GET http://127.0.0.1:5000/analysis
```

Example success response with illustrative values:

```json
{
  "cost": 3.85,
  "peakHour": "22:00",
  "tip": "Your air conditioner accounts for 64.9% of today's energy usage. Consider reducing its operating time.",
  "forecast": 120.0
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `cost` | number | Accumulated electricity cost for the latest simulated day in RM. |
| `peakHour` | string | Highest hourly consumption in that day (MYT), or `"N/A"`. For ties, select the earliest hour. |
| `tip` | string | One prioritised, data-driven saving recommendation. |
| `forecast` | number or null | Estimated cost in RM for the next 30 simulated days. Null means insufficient complete historical data. |

- HTTP 200: analysis succeeded. An empty dataset returns zero cost, N/A peak hour, a no-data tip and null forecast.
- HTTP 503: database or analysis dependency unavailable. Node-RED should show an unavailable status.
- HTTP 500: unexpected server failure. Do not pass error payloads to the normal dashboard formatter.

The endpoint and output are proposals until M2 and M4 confirm. If direct SQLite access is unsuitable, an alternative is for Node-RED to query the database and send readings to a POST analysis endpoint.

## 4. Group chat message

### M1

**What I agree with**

- Keep the existing four-field reading format and the five appliance identifiers.
- Sum `energy_kwh` directly for energy and cost calculations.
- Store timestamps in UTC and convert to Malaysia time for analysis.
- Keep electricity pricing in the analysis module.

**What I want to confirm**

- Live readings every 2 simulated minutes and 30 complete days of historical readings at 15-minute intervals.
- No missing or duplicate energy intervals when transitioning from historical to live data.
- All five appliances continue sending readings even when switched off.

### M2

**What I agree with**

- Keep HTTP POST for receiving simulator readings in Node-RED.
- Keep the analysis module in functional Python and real-time threshold alerts in Node-RED.

**What I want to confirm**

- Node-RED calls the Flask API at `GET http://127.0.0.1:5000/analysis` every 10 real seconds.
- Route successful analysis responses to the existing `Analysis in` link.
- Handle an unavailable API and retry on the next request.
- Disable automatic fake readings before integrating the actual simulator.

### M4

**What I agree with**

- Keep SQLite and the existing four-field `readings` table.
- Keep the existing dashboard output fields `cost`, `peakHour` and `tip`.
- Use Malaysia time and the latest simulated date for analysis.

**What I want to confirm**

- Direct read-only access to SQLite, including the actual database path and final schema.
- Use RM0.50/kWh as a configurable demonstration tariff and display the current simulated day's accumulated cost.
- Define peak hour as the hour with the highest energy usage during the current simulated day.
- Group energy by the reading's local timestamp consistently with the dashboard's current date query.
- Forecast the next 30 simulated days using the daily average of complete historical days (minimum 7 days).
- Add a `forecast` output field and corresponding dashboard widget.
- Display N/A for unavailable forecasts or peak hours, and distinguish an unavailable API from zero consumption.

Please confirm these points or suggest any changes.

## 5. Record team decisions

| Member | Confirmed / proposed changes | Date |
| --- | --- | --- |
| M1 — Jason | Confirmed all five items, including day boundaries | 24 December 2026 |
| M2 — Chun Shang | Pending | |
| M3 — Phing Hong | Pending | |
| M4 — Doris | Confirmed all nine items | 24 December 2026 |

Once agreed, update the shared [interfaces](../docs/interfaces.md) and [handoff](../handoff.md) with the final decisions. M3 will update [analysis README](README.md) with the API contract, run instructions and tests. M2 and M4 coordinate modifications to `node-red/flows.json`.

## References

- [Project README](../README.md)
- [Shared interfaces](../docs/interfaces.md)
- [Handoff and open questions](../handoff.md)
- [SQLite schema](../database/schema.sql)
- [Node-RED flows](../node-red/flows.json)
- [Current simulator implementation](https://github.com/GSheng05/energy-usage-monitoring/tree/simulator/simulator)
