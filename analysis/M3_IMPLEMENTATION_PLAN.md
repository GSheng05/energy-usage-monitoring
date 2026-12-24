# M3 implementation plan

Updated 25 December 2026 for [main at f3d45c7](https://github.com/GSheng05/energy-usage-monitoring/tree/f3d45c7316cab4a959e0df288df6066d157ac515).
See [M3 confirmations](M3_CONFIRMATIONS.md) for teammate replies, pending questions and the example response.

**Start with Phase 7.** Session 2 is implemented and its tests pass.
Phase 8A can also start immediately using a temporary database.

| Session | Phases | Status | Deliverable |
| --- | --- | --- | --- |
| 1 | 1–3 | Complete | Validated readings, energy and cost |
| 2 | 4–6 | Ready | Peak hour, one tip and 30-day forecast |
| 3 | 7 | After 4–6 | Pure calculation pipeline and four-field response tests |
| 4 | 8A–8B | Newly available after M4 confirmation | Read-only SQLite loader and database-to-result tests |
| 5 | 9–10 | Pending M2 agreement and shared integration | HTTP service and end-to-end checks |
| 6 | 11 | Document as work progresses | Handoff, report and demo |

All paths below are relative to `analysis/` unless noted. Use Python 3.10+, standard-library
`unittest` and existing helpers. Keep filesystem, database and HTTP calls outside the pure calculations.

## Session 1 — Core calculations

- [x] **Phase 1.** Centralise the simulator settings and configurable analysis defaults in `config.py`. Provide reusable readings in `tests/fixtures.py`.
- [x] **Phase 2.** Validate and normalise immutable readings in `energy.py`. Reject duplicates, group by MYT day, hour and appliance, and sum interval `energy_kwh` even if `watts` is zero.
- [x] **Phase 3.** Calculate household, daily and appliance costs in `cost.py` using decimal arithmetic and half-up rounding to two decimal places.

Baseline at review was 43 passing analysis tests. Keep `tests/test_energy.py` and `tests/test_cost.py` passing.

## Session 2 — Remaining analysis functions

### Phase 4 — Peak hour

- [x] Add `peak_hours.py` and `tests/test_peak_hours.py`. Pass readings for the latest simulated MYT date to `calculate_hourly_energy` and select the largest hourly kWh total across all appliances.
- [x] Format the result as `HH:00`. Use `N/A` for a missing peak. Proposed rules are earliest hour for ties and no peak for all-zero consumption.
- [x] Test a previous day with higher usage, multiple appliances in one hour, ties, zero and empty data. Verify that 16:00 UTC counts toward 00:00 on the next MYT day.

### Phase 5 — Saving tip

- [x] Add `saving_tips.py` and `tests/test_saving_tips.py`. Reuse appliance totals and household energy for the same day. Return one prioritised recommendation as a string.
- [x] Use the proposed `HIGH_USAGE_SHARE` of 0.50 for a dominant appliance. Choose a general tip below the threshold. Handle no readings and zero usage explicitly before division.
- [x] Test the threshold, tied appliances, low usage and empty inputs. Keep real-time alerts with M2 subject to team confirmation.

### Phase 6 — Forecast

- [x] Add `forecast.py` and `tests/test_forecast.py`. Examine the 30 MYT calendar days before the latest simulated date. Exclude the current partial day and incomplete days. Include complete zero-use days.
- [x] Check timestamps and all five appliance IDs at every expected reading. A regular historical day has 96 batches (480 rows). A regular live day has 720 batches (3,600 rows). Counts alone cannot establish completeness.
- [x] Test the history-to-live day separately. Allow the shorter last historical step to the live start and the subsequent two-minute cadence. If coverage cannot be verified from the stored timestamps, exclude that day. Do not require a new database column.
- [x] Calculate mean daily kWh across eligible days, multiply by `FORECAST_DAYS` (30) and reuse `calculate_cost` with the same tariff as today's cost. Round once. Return `None` below `MIN_FORECAST_HISTORY_DAYS` (proposed 7).
- [x] Test 6 versus 7 eligible days, the 30-day limit, missing off-appliance rows, zero consumption, mixed intervals and a changed tariff. Seven complete days averaging 8 kWh/day at RM0.50/kWh should yield RM120.00.

### M1 compatibility checks

- [x] Update simulator commands and record answers to M1's questions 5-7 in the [M3 handoff](handoff.md).
- [x] Test the default preload, first live batch and midnight rollover. Include the 00:00 interval in the new day's cost.
- [x] Support a known timezone-aware `live_start` to validate custom transitions. Keep conservative inference when the exact start is unavailable.

The M3 suite contains 85 tests. Shared Node-RED and database integration remain pending.

## Session 3 — Combined result

### Phase 7 — Pure pipeline and dashboard contract

- [ ] Add `pipeline.py` and `tests/test_pipeline.py`. Call `validate_readings` once, then `get_latest_date` and `filter_by_date`. Share today's readings across cost, peak and tip. Pass the full window to the forecast.
- [ ] Return exactly `cost` (number), `peakHour` (string), `tip` (string) and `forecast` (number or null). Keep decimal arithmetic internally and convert money to JSON numbers at the response boundary.
- [ ] Check the example in [section 3](M3_CONFIRMATIONS.md#3-analysis-api-contract). Test JSON encoding, a nonempty day with insufficient history, a valid zero bill and the proposed empty result (0, `"N/A"`, a no-data tip and null). Propagate failures separately.

## Session 4 — Read-only SQLite integration

M4 confirmed the path, schema and read-only access. Node-RED is the only production writer.
This session can use fixtures before M2 finishes routing and M4 finishes the dashboard.

### Phase 8A — Loader and isolated tests (ready now)

- [ ] Add a configurable path to `config.py`. Resolve the default `node-red/readings.db` from the repository root using `pathlib`, independent of the launch directory.
- [ ] Add `data_loader.py` using `sqlite3` with a file URI and `mode=ro`. In one read snapshot, find the latest simulated timestamp and select the four columns for its MYT day plus the preceding 30 days. Convert local day boundaries to UTC for the query. Close the connection after reading.
- [ ] Return dictionaries compatible with `validate_readings`. Return empty input for an existing empty table. Report missing files, unreadable databases and incompatible schemas with context. Never create, migrate or clear the live database.
- [ ] In `tests/test_data_loader.py`, populate a temporary database using [the actual schema](../database/schema.sql). Test a custom path, an alternate working directory, MYT boundaries, excluded old rows, empty and missing tables, and a missing file that stays missing. Verify writes fail on the reader connection.

### Phase 8B — Database-to-result tests (after 7 and 8A)

- [ ] In `tests/test_integration.py`, run the temporary database through the loader and pipeline. Compare the four fields with the same readings supplied directly.
- [ ] Test a complete preload, a missing appliance batch, midnight rollover and a valid zero-cost day. Verify that reading twice leaves all rows unchanged and a database failure never becomes a zero bill.

## Session 5 — Service and team integration

### Phase 9 — HTTP service (pending M2)

- [ ] Resolve the [seven M2 questions](M3_CONFIRMATIONS.md#2-decisions-and-open-questions). Confirm transport, URL, real-time polling interval, flow ownership, failure handling, alerts and test-data shutdown.
- [ ] If approved, add Flask to `requirements.txt` and implement `GET http://127.0.0.1:5000/analysis` in `app.py`. Compose the loader and pipeline without duplicating calculations.
- [ ] Use `tests/test_app.py` to verify the agreed status codes and response types. Proposed responses are 200 for success, 503 for unavailable storage and 500 for unexpected failures. Keep error bodies out of the normal dashboard formatter.

### Phase 10 — End-to-end checks with M1, M2 and M4

- [ ] **M1 and M2** verify the merged simulator sender against the merged intake flow. It selects `POST /readings?mode=historical` for preload and `POST /readings?mode=live` for live readings. Test a full historical day, the transition and a retry without loss or duplication.
- [ ] **M2 and M4** must keep one active intake handler, disable fake readings, connect validated batches to SQLite and use an isolated demo database. Verify 14,400 full-day rows plus 355 current-day rows at 17:30 MYT (14,755 total). Expect 14,760 after the first live batch. Replay a batch and confirm the count stays unchanged. An HTTP success alone does not prove persistence.
- [ ] **M2** connects polling (proposed every 10 real seconds) to `Analysis in` and passes failures to the dashboard. **M4** extends `Split analysis` and adds the Estimated 30-day cost (RM) widget.
- [ ] **M3** compares the dashboard with known SQLite totals. Test insufficient history, a valid RM 0.00 bill, service shutdown and recovery. Missing peak or forecast should show `N/A`. A failed service should show `Unavailable` and recover on the next successful poll.

## Session 6 — Handoff

### Phase 11 — Documentation, report and demo

- [ ] Record settled defaults and service details in [README.md](README.md). Coordinate updates to [interfaces](../docs/interfaces.md) and [handoff](../handoff.md). Document startup order, tariff changes, test commands and failure examples.
- [ ] Prepare the M3 report and slides with a worked cost and forecast, test evidence and a comparison between M3's pure functions and M1's object-oriented simulator.
- [ ] Rehearse a full run with the team and capture evidence of the four dashboard fields, midnight rollover and service recovery.

## Verification

Run from the repository root after each phase.

```powershell
python -B -m unittest discover -s analysis/tests -v
```

The Phase 4 tests cover previous-day exclusion and earliest-hour tie selection.
Retain those tests when implementing the combined pipeline in Phase 7.
