# M3 — Analysis Module: Confirmation Checklist

Updated 25 December 2026 against [main at 6982924](https://github.com/GSheng05/energy-usage-monitoring/tree/6982924926ffd94b5a1f667efb16a1a63e67f8b0).

M1 confirmed 5 of 5 items and M4 confirmed 9 of 9. M2's seven analysis integration
questions remain open. See the [M3 implementation plan](M3_IMPLEMENTATION_PLAN.md)
for the next steps, including read-only SQLite tests that can start now.

## 1. Existing interface to retain

- M1 sends readings to Node-RED via `POST /readings`. In M2's standalone flow, live mode
  requires all five appliances at one timestamp. For one historical reading or a non-empty
  historical batch, use `POST /readings?mode=historical`. M3 reads persisted rows from SQLite.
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

The shared [interfaces document](../docs/interfaces.md) now describes both request modes.
The replies below record the agreements. Implementation status is listed separately.

## 2. Decisions and open questions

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

**Implementation.** [PR #8](https://github.com/GSheng05/energy-usage-monitoring/pull/8)
merged the simulator. M1 tested the M2 and M4 flows separately. The combined
flow still needs testing. The default preload ends at 17:30 MYT, followed by
five live readings at 17:32. The 00:00 interval counts towards the new day.

[PR #10](https://github.com/GSheng05/energy-usage-monitoring/pull/10) added weekend schedules and recorded the
[M3 handoff](handoff.md) answers to questions 5-7 in [M1's handoff](../simulator/M1_HANDOFF.md).
The simulator keeps the same reading fields and intervals.

### M2 — Node-RED

[PR #7](https://github.com/GSheng05/energy-usage-monitoring/pull/7) merged a standalone [intake flow](../node-red/m2/ingestion.json)
and [tests](../node-red/tests/test_ingestion.py). It validates whole batches and emits
accepted data via `Validated readings out`. The shared flow still needs wiring to SQLite.
The intake change does not confirm the following analysis requests.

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

**Implementation.** The shared flow has `Analysis in` and a three-field `Split analysis`.
The forecast widget, fourth output and unavailable state are still pending.

### M3 — Analysis

| Decision | Current status |
| --- | --- |
| Functional Python | Implemented in [PR #5](https://github.com/GSheng05/energy-usage-monitoring/pull/5). Keep SQLite and HTTP separate from pure functions. |
| Billing period | Confirmed with M1 and M4. Use the latest simulated MYT day, including its midnight reading. |
| Tariff | Configurable demo default of RM0.50/kWh in [config.py](config.py). M1 recorded this rate in the simulator handoff. |
| Forecast | M4 agreed to the 30-day cost display. M3 proposes averaging up to 30 complete previous days with at least 7 complete days. |
| Tips and peak ties | Propose one rule-based tip, a 50% high-usage threshold and the earliest tied hour. |
| Tests and dependencies | Sessions 1 and 2 use the Python standard library and `unittest`. Flask remains proposed for HTTP only. |

## 3. Analysis API contract

M4 agreed to the four output fields. The endpoint, polling interval, HTTP status handling
and exact empty response remain proposals for M2 review.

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

## 4. Integration checks by owner

### M1

- **Agreed** — Keep all five appliances, including off readings, and continue from history into live data.
- **Check with M2** — [The sender](../simulator/sender.py)
  sets `?mode=historical` for preload and `?mode=live` for subsequent batches, including retries.
  These match M2's intake rules. Verify both reach SQLite once per timestamp and appliance.

### M2

- **Agreed by M3** — Keep simulator ingestion separate from the Python analysis service.
- **Please confirm** — Review the seven open items in section 2, including polling, failure
  handling and ownership. Coordinate with M4 to keep one active `POST /readings` handler,
  connect validated data to storage and disable automatic fake readings for the demo.

### M4

- **Agreed** — Use the confirmed database path, read-only access, MYT grouping and four output fields.
- **Integration check** — Verify the forecast widget and distinguish `N/A`, `Unavailable`
  and a valid RM 0.00 after M2 connects the flow.

### M3

- **Next** — Build and test the calculation pipeline and read-only loader independently of Node-RED.
- **Team review** — Review minimum complete days, peak ties and tip rules before the demo.

## 5. Decision record

| Owner | Evidence | Status on 25 December 2026 |
| --- | --- | --- |
| M1 | [PR #3](https://github.com/GSheng05/energy-usage-monitoring/pull/3), 24 December | All five agreed. Simulator merged in PR #8 and weekend schedules in PR #10. Combined flow test pending. |
| M2 | [PR #7](https://github.com/GSheng05/energy-usage-monitoring/pull/7) | Intake merged. Analysis polling and shared flow integration pending. |
| M3 | [PR #5](https://github.com/GSheng05/energy-usage-monitoring/pull/5) | Sessions 1 and 2 merged. [PR #9](https://github.com/GSheng05/energy-usage-monitoring/pull/9) includes the Session 2 calculations and tests. Phase 7 is next. |
| M4 | [PR #6](https://github.com/GSheng05/energy-usage-monitoring/pull/6), 24 December | All nine agreed. Dashboard changes pending. |

After the remaining decisions, update [interfaces](../docs/interfaces.md), [handoff](../handoff.md)
and the [analysis README](README.md). M2 and M4 coordinate edits to the [shared flow](../node-red/flows.json).

## References

- [Project README](../README.md)
- [SQLite schema](../database/schema.sql)
- [Simulator on main](../simulator/README.md)
