# M3 implementation plan

Updated 26 December 2026 for [main at 276385c](https://github.com/GSheng05/energy-usage-monitoring/tree/276385c37323ad14320a1f6a313a3082e0ee0b04).

**Phases 9, 9B, 10A and 10A.1 are implemented and locally verified.** [PR #11](https://github.com/GSheng05/energy-usage-monitoring/pull/11) merged the pipeline and read-only SQLite loader.
[PR #12](https://github.com/GSheng05/energy-usage-monitoring/pull/12) confirmed all seven M2 decisions and the [analysis API contract](M3_CONFIRMATIONS.md#3-analysis-api-contract).
Phase 10A passed on M3's machine using M2's standalone polling tab.
[PR #19](https://github.com/GSheng05/energy-usage-monitoring/pull/19) merged
the shared Node-RED integration and feature-based identifiers.
[PR #20](https://github.com/GSheng05/energy-usage-monitoring/pull/20)
restored the standalone Flask test's compatibility and consolidated the
Node-RED test documentation. The Phase 10A.1 revision retains that fix
and derives reciprocal receiver links from the shared test harness.
PR #21 merged the Phase 10A.1 revision. PR #22 updated the dashboard
labels and tip size without changing the analysis contract. Phase 10B's
shared-runtime test is implemented; its complete live run remains pending.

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
| 5 | 9, 9B, 10A, 10A.1, 10B | 9, 9B, 10A and 10A.1 verified; 10B test implemented; live run pending | HTTP service, Python setup and end-to-end checks |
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
- [x] Test the threshold, tied appliances, low usage and empty inputs. M2 owns real-time alerts.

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
At this stage, shared Node-RED and database integration had not yet been tested.

## Session 3 — Combined result

### Phase 7 — Pure pipeline and dashboard contract

- [x] Accept an optional timezone-aware `live_start` and pass it to `calculate_forecast` for custom runs. Leave it unset if unknown. The four stored fields cannot resolve every ambiguous transition.
- [x] Add `pipeline.py` and `tests/test_pipeline.py`. Call `validate_readings` once, then `get_latest_date` and `filter_by_date`. Share today's readings across cost, peak and tip. Pass the full window to the forecast.
- [x] Return exactly `cost` (number), `peakHour` (string), `tip` (string) and `forecast` (number or null). Keep decimal arithmetic internally and convert money to JSON numbers at the response boundary.
- [x] Check the example in [section 3](M3_CONFIRMATIONS.md#3-analysis-api-contract). Test JSON encoding, a nonempty day with insufficient history, a valid zero bill and the confirmed empty result (0, `"N/A"`, a no-data tip and null). Propagate failures separately.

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
The tests use isolated fixtures built from M4’s schema.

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

### Phase 9 — Flask service (complete)

- [x] M2 confirmed the [seven integration decisions](M3_CONFIRMATIONS.md#2-decisions-and-open-questions). M3 serves analysis on the same machine. M2 handles polling, retries, availability messages and real-time alerts.
- [x] Add Flask to `requirements.txt`. Implement `GET http://127.0.0.1:5000/analysis` in `app.py` using `analyze_readings(load_readings())`. Keep SQLite read-only and reuse the existing calculations.
- [x] Return HTTP 200 JSON with exactly `cost` (number), `peakHour` (string), `tip` (string) and `forecast` (number or null). For an empty table return zero cost, `"N/A"`, the existing no-data tip and a null forecast. Keep a valid zero forecast numeric.
- [x] Map `DataLoadError` or unavailable dependencies to HTTP 503 and unexpected failures to HTTP 500. Return separate error bodies without internal paths or tracebacks. Never convert failures into a successful zero bill.
- [x] In `tests/test_app.py`, use Flask's test client and temporary SQLite fixtures. Compare a full preload with the direct pipeline. Cover empty data, zero usage, insufficient history, unavailable storage and unexpected errors. Check status codes, JSON types and the exact success fields.
- [x] Document installation, startup and a sample GET in `README.md`. Time a representative request with 14,755 rows against M2's five-second timeout. Check database lock waits as part of the response time.

Phase 9 adds nine API tests. All 130 analysis tests passed with warnings
treated as errors, and all 42 simulator tests passed. Local HTTP checks
used Flask 3.0.3 on Python 3.12 with 14,755 actual simulator readings
(seed 0, 25 December 2026 at 17:30 MYT) in an isolated database.
Three successful requests took 0.495-0.737 s. SQLite now uses a two-second
lock wait; a locked database returned HTTP 503 in 3.203 s and a recovered
request returned HTTP 200 in 0.545 s. All observed requests were within
M2's five-second timeout. This phase preceded shared Node-RED integration.

### Phase 9B - Python environment standardisation

- [x] Standardise a repository-root `.venv/` for Python 3.10+ and verify its
  interpreter uses isolated site-packages. Create a separate environment
  per checkout using an existing Python installation.
- [x] Confirm the existing root `.gitignore` excludes `.venv/`. Keep
  `analysis/requirements.txt` as the shared Flask dependency specification.
  No new dependencies or setup scripts are needed.
- [x] Document standard installation, VS Code interpreter selection,
  simulator and Flask startup, and test commands in the root README,
  analysis README and handoff.
- [x] Verify Flask startup, the four-field HTTP 200 response against a
  copy of existing SQLite data, read-only database access, and dependency
  consistency in the isolated environment.
- [x] Run all 130 analysis tests and 42 simulator tests in the same
  environment. Both suites passed.

Verification used a newly created, isolated Python 3.12.7 environment in
a writable staging checkout, with Flask 3.0.3 and its dependencies from
the existing local package cache because package-index access was
unavailable. The requirements check and `pip check` passed. The actual
`python -m analysis.app` entry point started and a local HTTP GET returned
the same result as the direct pipeline. Fresh online installation remains
to be checked on a normal network connection.

Each member should create the environment in their own checkout using the
[root setup instructions](../README.md#python-setup-once-per-checkout).
Do not distribute the test environment or commit it. No analysis logic,
simulator code, database schema or API contract changed.

### Phase 10A - Standalone M2 and M3 polling test (locally verified)

- [x] M2 delivered seven staging flows through PRs #7, #13 and
  [#14](https://github.com/GSheng05/energy-usage-monitoring/pull/14),
  including [analysis polling](../node-red/flows/analysis_polling.json).
- [x] M3 verified that M2's response validator accepts populated and empty
  Flask results and reports a missing database as unavailable.
- [x] Run M2's polling tab in an isolated Node-RED runtime
  against the real Flask service on the same computer. Use a test database
  and inspect both outputs without editing the shared `flows.json`.
- [x] Check startup and 10-second polling, the five-second timeout and
  overlap protection. Compare each successful four-field result with
  `GET /analysis` using unchanged readings. Verify separate availability
  status, no data output on failure and recovery after restarting Flask.
- [x] Add a repeatable [integration test](../node-red/tests/test_flask_integration.py)
  and [setup instructions](README.md#session-5---standalone-node-red-integration-phase-10a).
  Exercise complete, incomplete, empty and zero-use datasets, HTTP 503,
  HTTP 500, malformed JSON, timeout and connection refusal. Record the
  results in [handoff](handoff.md#phase-10a---m2-and-m3-standalone-test).

M3's local test on 25 December 2026 used Python 3.13.3, Flask 3.1.3,
Node.js 22.13.0 and Node-RED 5.0.12. The test reused the existing M2 runtime
and capture helpers with short readiness probes, and the production
polling settings were unchanged. Seven successful responses matched both
the direct pipeline and the real Flask GET. The 14,755-row test fixture
returned RM3.00, `00:00`, an air-conditioner tip and RM120.00 forecast.
Scheduled intervals were 9.990 and 10.018 seconds; direct GETs for the
full fixture took 0.249-0.323 seconds. The slow response timed out after
5.068 seconds, a manual overlapping trigger was skipped, and all five
failure scenarios emitted only unavailable status and diagnostics.
Restarting Flask restored the result automatically on the next poll.
All 132 analysis and 42 simulator regression tests passed.

The test used disposable data and flows, not a deployed dashboard.
M2 can repeat it with the documented command. No production service,
calculation or polling logic needed changing.

### Phase 10A.1 - Compatibility with M2's feature-based identifiers

- [x] Retain PR #20's corrected node and diagnostic event identifiers,
  feature-based direct-check header and runtime naming. They match the
  renamed [polling export](../node-red/flows/analysis_polling.json).
- [x] Reuse the existing polling test harness and derive the reciprocal
  result and status links from its receiver definitions.
- [x] Confirm the revised isolated flow is identical to PR #20's flow,
  with 25 unique nodes, valid wire targets and reciprocal links. Preserve
  startup, scheduling, timeout and recovery coverage.
- [x] Rerun the standalone real-Flask integration test and regression suites.
- [x] Record the results in the handoff and confirm Phase 10B readiness.

On 26 December 2026, against PR #20 plus the revision, all 132 analysis
tests, 42 simulator tests, 50 M2
polling tests and the real-Flask standalone integration test passed
(225 tests in total). The real-service test passed in 114.838 seconds.
The full preload produced unchanged values (RM3.00 cost, `00:00` peak,
air-conditioner tip and RM120.00 forecast). The observed polling intervals
were 9.992 and 10.007 seconds, full-preload direct GETs took 0.109-0.131
seconds, and the timeout was 5.032 seconds. Overlap protection, HTTP 503,
HTTP 500, malformed JSON, connection refusal and recovery all passed with
the renamed events. No production flows or analysis logic needed changing.

### Phase 10B - Shared integration with M1, M2 and M4

- [x] M4 confirmed all ten integration decisions in [PR #15](https://github.com/GSheng05/energy-usage-monitoring/pull/15).
- [x] **M4** prepared the dashboard links, alerts, settings and forecast
  widget in [PR #17](https://github.com/GSheng05/energy-usage-monitoring/pull/17).
- [x] **M2** integrated the seven processing tabs and SQLite/dashboard
  connections into `node-red/flows.json` in PR #19. The shared flow has
  one `POST /readings` handler and a disabled `Every 2 s` injector.
- [ ] **M2 and M4** ensure the manual `Sample analysis` injector is disabled
  for joint verification and use an isolated demo database.
- [ ] **M1, M2 and M4** check `?mode=historical` sends data to storage only and `?mode=live` sends data to storage and live processing. Verify SQLite counts after preload (14,400 + 355 = 14,755), the first live batch (14,760) and replay (still 14,760). HTTP acceptance alone does not verify persistence.
- [ ] **M2 and M3** confirm the deployed poller forwards only validated HTTP 200 results through `Analysis out` to M4's `Analysis in`. Verify `{"available": true}` arrives separately through `Analysis status out` to `Analysis status in`.
- [ ] **M2 and M4** test HTTP 503, HTTP 500, timeouts, connection failures and malformed responses. Send `{"available": false}` to M4's status input, keep errors out of `Split analysis`, display `Unavailable` and keep live monitoring and alerts running. Retry on the next scheduled poll and restore values on success.
- [x] **M4** extended `Split analysis` to four outputs and added the
  forecast widget. Verify formatting and recovery during the joint checks.
- [ ] **M3** compare all four dashboard fields with Flask and the direct pipeline for weekday, weekend and midnight runs. Check costs against SQLite totals, insufficient history, valid zero usage and recovery after stopping and restarting Flask.

#### Phase 10B implementation and verification status

- [x] Implement the [shared real-Flask integration test](../node-red/tests/test_shared_flask_integration.py).
- [x] Reuse the isolated shared-flow harness, disable the manual sample
  injector in the temporary flow and retain the 10-second scheduler.
- [x] Add checks for real simulator preload, first live batch, duplicate
  replay, Friday-to-Saturday midnight rollover and Saturday afternoon.
- [x] Compare direct calculations and the Flask response with independent
  SQLite totals; check all four widget inputs and the separate availability
  and diagnostic channels in the automated live test.
- [x] Include empty/insufficient history, zero usage, HTTP 503/500, malformed
  JSON, timeout, overlap suppression and service outage/recovery scenarios.
- [x] Verify the final flow builder offline: both scheduling modes produce
  the same 130-node flows as the preceding harness with valid references.
- [ ] Complete the real Node-RED test and full regression discovery in an
  approved local-only test environment. The runtime run was interrupted by
  an external network restriction after its startup check.

The earlier shared mock-API suite passed all 35 tests before the equivalent
flow-builder refactor. The Phase 10B Python regression run passed 132 analysis
and 42 simulator tests. An offline run using the real simulator with a local
SQLite test sender and Flask's in-process test client confirmed the calculation,
row counts, rollover, forecast, empty/sparse/zero cases and HTTP 503/500
recovery. It did not exercise Node-RED's live HTTP intake or dashboard.
The [handoff](handoff.md#phase-10b---shared-system) records the measurements.
Full shared-runtime verification remains a prerequisite for marking Phase 10B
complete. The Node-RED suite now discovers 308 tests, including the new test;
the full suite has not been confirmed passing on this revision.

## Session 6 — Handoff

### Phase 11 — Documentation, report and demo

- [ ] Record settled defaults and service details in [README.md](README.md). Coordinate updates to [interfaces](../docs/interfaces.md) and [handoff](../handoff.md). Document startup order, tariff changes, test commands and failure examples.
- [ ] Prepare the M3 report and slides with a worked cost and forecast, test evidence and a comparison between M3's pure functions and M1's object-oriented simulator.
- [ ] Rehearse a full run with the team and capture evidence of the four dashboard fields, midnight rollover and service recovery.

## Verification

Run from the repository root after each phase.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s analysis/tests -v
.\.venv\Scripts\python.exe -B -m unittest discover -s simulator/tests -t simulator
```

The second command runs the simulator suite, including weekend schedules.

Phase 10B's dedicated test command (after local-only runtime verification is
available) is:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_shared_flask_integration.py -v
```

It uses disposable flows, temporary SQLite data and free loopback ports.
It requires the existing Node-RED packages and Flask, and runs the real
10-second polling schedule. See the [Node-RED testing guide](../node-red/README.md)
for the remaining regression commands.

For Phase 10A.1, free port 5000, install the locked Node-RED dependencies
if needed, and run the two polling suites from the repository root:

```powershell
.\.venv\Scripts\python.exe -B -m unittest node-red/tests/test_flask_integration.py -v
.\.venv\Scripts\python.exe -B -m unittest node-red/tests/test_analysis_polling.py -v
```
