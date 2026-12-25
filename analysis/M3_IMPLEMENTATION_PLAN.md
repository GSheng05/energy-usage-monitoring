# M3 implementation plan

Updated 25 December 2026 for [main at 6982924](https://github.com/GSheng05/energy-usage-monitoring/tree/6982924926ffd94b5a1f667efb16a1a63e67f8b0).
See [M3 confirmations](M3_CONFIRMATIONS.md) for teammate replies, pending questions and the example response.

**Session 4 is complete.** Session 5 remains pending M2 agreement and shared integration. Session 2 merged in [PR #9](https://github.com/GSheng05/energy-usage-monitoring/pull/9).
Resolve the Phase 9 questions before implementing the HTTP service.

[PR #10](https://github.com/GSheng05/energy-usage-monitoring/pull/10) added weekend appliance schedules and recorded M3's
answers in [M1's handoff](../simulator/M1_HANDOFF.md#weekends). The four reading
fields, five appliances and sampling intervals are unchanged. Apply the same
flat demo rate on all days and give each complete day equal weight in the
forecast. No separate weekend calculation is required.

| Session | Phases | Status | Deliverable |
| --- | --- | --- | --- |
| 1 | 1–3 | Complete | Validated readings, energy and cost |
| 2 | 4–6 | Complete | Peak hour, one tip and 30-day forecast |
| 3 | 7 | Complete | Pure calculation pipeline and four-field response tests |
| 4 | 8A–8B | Complete | Read-only SQLite loader and database-to-result tests |
| 5 | 9–10 | Pending M2 agreement and shared integration | HTTP service and end-to-end checks |
| 6 | 11 | Document as work progresses | Handoff, report and demo |

All paths below are relative to `analysis/` unless noted. Use Python 3.10+, standard-library
`unittest` and existing helpers. Keep filesystem, database and HTTP calls outside the pure calculations.

## Session 1 — Core calculations

- [x] **Phase 1.** Centralise the simulator settings and configurable analysis defaults in `config.py`. Provide reusable readings in `tests/fixtures.py`.
- [x] **Phase 2.** Validate and normalise immutable readings in `energy.py`. Reject duplicates, group by MYT day, hour and appliance, and sum interval `energy_kwh` even if `watts` is zero.
- [x] **Phase 3.** Calculate household, daily and appliance costs in `cost.py` using decimal arithmetic and half-up rounding to two decimal places.

Baseline at review was 43 passing analysis tests. Keep `tests/test_energy.py` and `tests/test_cost.py` passing.

## Session 2 — Peak hour, saving tips and forecast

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
- [x] Check M1's merged weekend schedules in memory. Run seed 0 at 17:30 MYT
  on 25, 26 and 27 December 2026 with 30 historical days. Check preload,
  first live batch and midnight against independent sums of interval kWh.

All 85 analysis tests and 42 simulator tests passed at this revision.
The Saturday preload produced RM2.95 for the current day, a 14:00 peak and
a forecast of RM101.77. These are example results for this seed and date.
Shared Node-RED and database integration remain pending.

## Session 3 — Combined result

### Phase 7 — Pure pipeline and dashboard contract

- [x] Accept an optional timezone-aware `live_start` and pass it to `calculate_forecast` for custom runs. Leave it unset if unknown. The four stored fields cannot resolve every ambiguous transition.
- [x] Add `pipeline.py` and `tests/test_pipeline.py`. Call `validate_readings` once, then `get_latest_date` and `filter_by_date`. Share today's readings across cost, peak and tip. Pass the full window to the forecast.
- [x] Return exactly `cost` (number), `peakHour` (string), `tip` (string) and `forecast` (number or null). Keep decimal arithmetic internally and convert money to JSON numbers at the response boundary.
- [x] Check the example in [section 3](M3_CONFIRMATIONS.md#3-analysis-api-contract). Test JSON encoding, a nonempty day with insufficient history, a valid zero bill and the proposed empty result (0, `"N/A"`, a no-data tip and null). Propagate failures separately.

#### Weekend regression checks in `tests/test_pipeline.py`

- [x] Build a seven-day fixture with five complete 6 kWh weekdays and two complete
  9 kWh weekend days. At RM0.50/kWh, expect RM102.86 for 30 days. Exclude the
  current partial day. Remove one off-appliance reading from a complete weekend
  day and expect a null forecast because only six days remain.
- [x] Test a Saturday with the highest hourly kWh at 14:00 and a weekday with
  a later evening peak. Assert that the peak and tip follow actual consumption.
  Changing the current day's usage should leave the forecast unchanged.
- [x] Override the tariff once for both cost and forecast. Peak hour and tip
  should stay the same when only the price changes.

Session 3 adds 14 pipeline tests; all 99 analysis tests pass.
The combined result was also checked in memory with M1's simulator at
17:30 MYT on 25, 26 and 27 December 2026 (seed 0), using the preload,
first live batch and midnight rollover. No database or Node-RED was used.

## Session 4 — Read-only SQLite integration

M4 confirmed the path, schema and read-only access. Node-RED is the only production writer.
This session can use fixtures before M2 finishes routing and M4 finishes the dashboard.

### Phase 8A — Loader and isolated tests

- [x] Add a configurable path to `config.py`. Resolve the default `node-red/readings.db` from the repository root using `pathlib`, independent of the launch directory.
- [x] Add `data_loader.py` using `sqlite3` with a file URI and `mode=ro`. In one read snapshot, find the latest simulated timestamp and select the four columns for its MYT day plus the preceding 30 days. Convert local day boundaries to UTC for the query. Close the connection after reading.
- [x] Return dictionaries compatible with `validate_readings`. Return empty input for an existing empty table. Report missing files, unreadable databases and incompatible schemas with context. Never create, migrate or clear the live database.
- [x] In `tests/test_data_loader.py`, populate a temporary database using [the actual schema](../database/schema.sql). Test a custom path, an alternate working directory, MYT boundaries, excluded old rows, empty and missing tables, and a missing file that stays missing. Verify writes fail on the reader connection.

### Phase 8B — Database-to-result tests

- [x] In `tests/test_integration.py`, run the temporary database through the loader and pipeline. Compare the four fields with the same readings supplied directly.
- [x] Test a complete preload, a missing appliance batch, midnight rollover and a valid zero-cost day. Verify that reading twice leaves all rows unchanged and a database failure never becomes a zero bill.
- [x] Load a Friday-to-Saturday rollover in MYT. Check that 16:00 UTC starts the
  new day, its interval counts towards Saturday's cost and the completed Friday
  enters the forecast window. Compare with the same input passed directly to Phase 7.

Session 4 adds 14 loader tests and 8 database-to-result tests. All 121
analysis tests pass. The loader also passed a concurrent-writer snapshot
check and preserves the actual schema and existing rows.
An isolated SQLite run of M1's seed-0 simulator on 25 and 26 December
2026 at 17:30 MYT matched the direct pipeline for all four fields
at preload, first live batch and midnight. At midnight the database
still held 15,730 rows, while the loader returned 15,250 after the
oldest historical day moved outside the window. The production
database and Node-RED were not used.

## Session 5 — Service and team integration

### Phase 9 — HTTP service (pending M2)

- [ ] Resolve the [seven M2 questions](M3_CONFIRMATIONS.md#2-decisions-and-open-questions). Confirm transport, URL, real-time polling interval, flow ownership, failure handling, alerts and test-data shutdown.
- [ ] If approved, add Flask to `requirements.txt` and implement `GET http://127.0.0.1:5000/analysis` in `app.py`. Compose the loader and pipeline without duplicating calculations.
- [ ] Use `tests/test_app.py` to verify the agreed status codes and response types. Proposed responses are 200 for success, 503 for unavailable storage and 500 for unexpected failures. Keep error bodies out of the normal dashboard formatter.

### Phase 10 — End-to-end checks with M1, M2 and M4

- [ ] **M1 and M2** verify the merged simulator sender against the merged intake flow. It selects `POST /readings?mode=historical` for preload and `POST /readings?mode=live` for live readings. Test a full historical day, the transition and a retry without loss or duplication.
- [ ] **M2 and M4** must keep one active intake handler, disable fake readings, connect validated batches to SQLite and use an isolated demo database. Verify 14,400 full-day rows plus 355 current-day rows at 17:30 MYT (14,755 total). Expect 14,760 after the first live batch. Replay a batch and confirm the count stays unchanged. An HTTP success alone does not prove persistence.
- [ ] **M2** connects polling (proposed every 10 real seconds) to `Analysis in` and passes failures to the dashboard. **M4** extends `Split analysis` and adds the Estimated 30-day cost (RM) widget.
- [ ] **M3** compares all four dashboard fields with the Python results for both weekday and weekend runs. Check costs against SQLite totals. Test insufficient history, a valid RM 0.00 bill, service shutdown and recovery. Missing peak or forecast should show `N/A`. A failed service should show `Unavailable` and recover on the next successful poll.

## Session 6 — Handoff

### Phase 11 — Documentation, report and demo

- [ ] Record settled defaults and service details in [README.md](README.md). Coordinate updates to [interfaces](../docs/interfaces.md) and [handoff](../handoff.md). Document startup order, tariff changes, test commands and failure examples.
- [ ] Prepare the M3 report and slides with a worked cost and forecast, test evidence and a comparison between M3's pure functions and M1's object-oriented simulator.
- [ ] Rehearse a full run with the team and capture evidence of the four dashboard fields, midnight rollover and service recovery.

## Verification

Run from the repository root after each phase.

```powershell
python -B -m unittest discover -s analysis/tests -v
python -B -m unittest discover -s simulator/tests -t simulator
```

The second command runs the simulator suite, including weekend schedules.
