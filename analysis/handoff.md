# M3 handoff to M1

Answers to questions 5-7 in the [simulator handoff](../simulator/M1_HANDOFF.md).

## 5. Are 30 full days enough for the forecast?

**Yes.** Keep 30 complete days of history. M3 needs at least seven complete days
within that window and excludes the current simulated day from the average.

## 6. Should weekends differ from weekdays?

**Yes.** Please vary appliance usage times on weekends to make the simulated
household patterns more realistic. For example, the air conditioner could
also run on weekend afternoons.

Keep the reading format, five appliance identifiers and sampling intervals
unchanged. M3 can use the same calculations for both weekdays and weekends.

## 7. Will the tariff charge more at certain hours?

**No.** M3 uses a configurable flat demonstration rate of RM0.50/kWh at all
hours, including weekends. Saving tips focus on reducing energy consumption.

---

# M3 implementation and integration handoff (25 December 2026)

## 8. Implementation status

M3 has completed Phases 1-9 and 9B, including the local Flask service,
project virtual environment setup, browser routes and code review.
M2's analysis polling implementation was merged in PR #14 as a staging
flow. Shared Node-RED wiring with M4 and end-to-end verification
(Phase 10) are still pending.

- Functional Python calculations for daily electricity cost, peak hour,
  energy-saving tips and an estimated 30-day cost forecast.
- Direct aggregation of interval `energy_kwh`, using Malaysia time (UTC+8)
  for day and hour grouping.
- A configurable flat demonstration tariff of RM0.50/kWh in
  `analysis/config.py` (`TARIFF_RATE`). Change the rate there and restart
  Flask to update both cost and forecast.
- Forecast from the preceding 30 calendar days, using at least seven
  complete days and excluding the current simulated day. Weekday and
  weekend readings use the same calculation.
- Read-only SQLite access to `node-red/readings.db`, with a fresh snapshot
  on every API request. M3 never writes readings or changes the schema.
- Flask API at `GET http://127.0.0.1:5000/analysis`.
- The root URL redirects to `/analysis`. The favicon request returns
  HTTP 204, so browsers no longer report those two routes as missing.
- All 132 analysis tests (including 11 API tests) and 42 simulator
  tests passed with the project environment (Python 3.13.3, Flask 3.1.3).
  Python 3.12.7 with Flask 3.0.3 also passed the earlier Phase 9B checks.
- Timestamp parsing reuses the last parsed timestamp across consecutive
  appliance readings. The review verified unchanged results for M1's
  14,755-reading preload and first live batch.
- M2's response validator accepted actual Flask responses for populated
  and empty databases (HTTP 200) and correctly reported a missing database
  as unavailable (HTTP 503). This was an isolated function-level check;
  the full shared flow still requires testing.

See the [analysis README](README.md) for detailed rules and test commands,
and the [implementation plan](M3_IMPLEMENTATION_PLAN.md) for remaining work.

## 9. Handoff to M2 - analysis API polling

M3's Flask API is ready for M2 to use. The four-field contract from
[M2's confirmations, section 7](../node-red/M2_CONFIRMATIONS.md#7-analysis-integration)
is unchanged. Analysis calculations remain in Python.

[M2's Analysis Polling flow](../node-red/flows/analysis_polling.json) was
merged in [PR #14](https://github.com/GSheng05/energy-usage-monitoring/pull/14).
It already implements the agreed schedule, timeout, validation and
availability handling. As recorded in [M2's handoff to M4](../node-red/M2_TO_M4.md),
the seven staging flows were tested against a mock API. They still need
to be integrated into the shared `node-red/flows.json` with M4.

Before testing the real service, complete section 10 on the same machine
that runs Node-RED. Do not start a second polling flow or change the
endpoint, timeout or payload fields.

### API contract

| Setting | Value |
| --- | --- |
| Method and URL | `GET http://127.0.0.1:5000/analysis` |
| Request body | None |
| Host/port | Loopback `127.0.0.1:5000` (same computer as Node-RED and SQLite) |
| Response | JSON |
| Polling interval | Every 10 real seconds |
| Request timeout | 5 seconds; skip overlapping polls |

Example successful response (HTTP 200, existing empty readings table):

```json
{
  "cost": 0.0,
  "peakHour": "N/A",
  "tip": "No energy usage data available yet.",
  "forecast": null
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `cost` | Finite non-negative number | Accumulated electricity cost (RM) for the latest simulated MYT day |
| `peakHour` | String | Highest-energy hour in `HH:00` format, or `N/A` |
| `tip` | Non-empty string | One energy-saving recommendation or a no-data message |
| `forecast` | Finite non-negative number or null | Estimated next 30-day cost (RM); null when history is insufficient |

### Poller behaviour (M2-08)

Use the existing `M2 - Analysis Polling` tab. Its export has two Link out
nodes named `Analysis out` (`m2_anl_analysis_out`) and
`Analysis status out` (`m2_anl_status_out`). The M2-prefixed names below
refer to those nodes. Connect them to M4's corresponding Link in nodes
during the coordinated integration. Keep the HTTP Request node returning
text so the existing validator can parse and validate the JSON.

- On HTTP 200, validate the four fields and send the result as
  `msg.payload` from `M2 Analysis out` to M4's `Analysis in`. Send
  `{"available": true}` separately through `M2 Analysis status out`
  to `M4 Analysis status in`.
- On HTTP 503, HTTP 500, timeout, connection failure or malformed
  response, send `{"available": false}` through the status link.
  Do not forward error objects to `Split analysis`.
- Poll once at startup and every 10 real seconds. Skip overlapping
  requests. Retry on the next scheduled poll after a failure and restore
  the values and availability on the next valid response.
- Keep live readings, power monitoring and alerts working even when
  Flask is unavailable. M2 retains ownership of threshold and duration
  alerts; M3's saving tip is not a real-time alert.
- Treat zero cost, a zero forecast and a null forecast as valid results,
  not connection failures. Do not replace a missing forecast with zero.

| HTTP status | Meaning | JSON error body |
| --- | --- | --- |
| 200 | Analysis succeeded (including empty data) | Not applicable |
| 503 | Database unavailable, locked beyond the wait limit or unreadable | `{"error":"Analysis database unavailable"}` |
| 500 | Unexpected analysis failure | `{"error":"Internal analysis error"}` |

Flask logs diagnostic details locally. M3 limits SQLite lock waiting to
two seconds. Controlled local GET requests against 14,755 readings took
approximately 0.5-0.7 seconds; an exclusive database lock returned 503 in
approximately 3.2 seconds. These are test observations, not guaranteed
response times. Keep the agreed five-second timeout.

## 10. Flask setup - all members

### 10.1. Obtain the project and check Python (once per checkout)

Get the repository version containing M3's Flask API and Phase 9B
changes, after they are committed and shared. Run the following from the
`energy-usage-monitoring/` repository root. If you have already cloned
the project, open that folder in VS Code and use its terminal. New
checkouts can follow the clone steps in the [root README](../README.md#python-setup-once-per-checkout).

Python 3.10 or later with `venv` and `ensurepip` is required.
Python 3.12 and 3.13 have been verified; no Anaconda installation is
required. The initial dependency installation needs access to a Python
package index unless the packages are already available locally.

Windows PowerShell:

```powershell
python --version
python -c "import sys, venv, ensurepip; print(sys.executable)"
```

Confirm the displayed interpreter is compatible before creating the
environment. If Python points to an unsuitable installation, use the
Windows Python launcher (`py -0p` to list installations) or select a
compatible interpreter in VS Code and use its full path once. Do not
copy another member's absolute Python path.

### 10.2. Create the environment and install Flask (once per checkout)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r analysis/requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

If the Windows Python launcher is available, `py -3 -m venv .venv`
is an alternative to the first command (check the selected Python
version first). Each member creates their own `.venv/`; it is ignored
by Git. Do not commit or copy the environment. Flask's dependency range
is maintained in `analysis/requirements.txt`. Re-run the installation
command after dependency changes.

Verify installation using the project interpreter:

```powershell
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -c "import sys, flask; print(sys.executable); print(flask.__file__)"
.\.venv\Scripts\python.exe -m pip show Flask
```

The executable should be inside `.venv/Scripts/` and Flask should be
inside `.venv/Lib/site-packages/`. The dependency check should report
no broken requirements.

On macOS/Linux, create the environment with `python3 -m venv .venv`
and use `./.venv/bin/python` in place of
`.\.venv\Scripts\python.exe` for every subsequent command. Windows
is the environment used for verification.

### 10.3. Select the VS Code interpreter

1. Press Ctrl+Shift+P and choose **Python: Select Interpreter**.
2. Select the project's `.venv/Scripts/python.exe` (or
   `.venv/bin/python` on macOS/Linux).
3. If imports are still underlined, choose **Developer: Reload Window**.

The editor interpreter and an existing terminal may differ. For example,
`import flask` can be resolved by Pylance while a bare `python` command
uses the global interpreter and fails. Use the explicit project
interpreter in every command below, so activation is unnecessary.

If you prefer activation in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -c "import sys, flask; print(sys.executable); print(flask.__file__)"
```

Use `deactivate` to leave the environment after stopping any service
running in that terminal. If PowerShell blocks the activation script,
use the explicit interpreter commands without changing execution policy.

### 10.4. Start and check the Flask API

In a terminal from the repository root:

```powershell
.\.venv\Scripts\python.exe -m analysis.app
```

Expected startup output includes `Running on http://127.0.0.1:5000`.
The Flask development server warning is normal for our local demo.
Keep this terminal running.

Open http://127.0.0.1:5000/analysis in a browser. Opening
http://127.0.0.1:5000/ also works because it redirects to `/analysis`.
The favicon route returns HTTP 204 without an icon. M2 should continue
requesting `/analysis` directly.

In another PowerShell terminal, check the JSON:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:5000/analysis'
```

For details including the HTTP status, use:

```powershell
curl.exe -i http://127.0.0.1:5000/analysis
```

The API uses the existing `node-red/readings.db` and returns the four
fields in section 9. Python includes SQLite, so no separate SQLite
installation is needed for Flask. An existing empty readings table
returns HTTP 200; insufficient complete history returns a null forecast.

If the database is absent or unavailable, HTTP 503 is expected.
Let the integrated Node-RED storage flow create and populate it. Do not
manually fabricate data in the shared database or point M3 to a different
database while M4 is writing to the default one.

Press Ctrl+C in the Flask terminal to stop the service. Restart it after
changing the tariff or Python source code.

### 10.5. Common setup problems

| Problem | What to do |
| --- | --- |
| `ModuleNotFoundError: No module named 'flask'` | Install requirements with the project's Python executable and start Flask using that same executable. |
| Import appears red in VS Code | Select the project's `.venv` interpreter and reload the editor. Do not reinstall Flask globally. |
| Bare `python` fails but the red underline disappears | The terminal still uses another interpreter. Use explicit `.venv` commands or activate the environment. |
| Browser cannot connect | Check that Flask is running on port 5000 in its own terminal. |
| Address already in use | Stop the existing Flask instance if it is yours, or check which local process holds port 5000. Keep the agreed port for M2. |
| HTTP 404 | Check that the URL is `/analysis` and the latest M3 code is running. |
| HTTP 503 | Check that Node-RED has created `node-red/readings.db` with M4's readings schema and can write to it. Review the Flask terminal for storage errors. |
| Forecast is null | Fewer than seven complete days are available. This is a valid result. |

### Run the complete system (after shared flows are integrated)

Run all three services on the same computer using separate terminals.
Start from the repository root in each terminal.

1. **Node-RED** - install its dependencies if needed, then start it.

   ```powershell
   cd node-red
   npm install
   npm start
   ```

   Open the editor at http://127.0.0.1:1880. Deploy the integrated flows
   with one active `POST /readings` handler and the fake `Every 2 s`
   injector disabled. Disable the old `Sample analysis` injector before
   enabling real analysis results. Use a clean, isolated demo database
   agreed with M4, without mixing unrelated simulation runs.

2. **Simulator (M1)** - send historical and live readings to Node-RED.

   ```powershell
   .\.venv\Scripts\python.exe simulator/main.py
   ```

3. **Analysis API (M3)** - start Flask as described above.

   ```powershell
   .\.venv\Scripts\python.exe -m analysis.app
   ```

   Flask can also start before the simulator. It returns the current
   database state and M2 retries if the database is not yet available.

4. **Dashboard (M4)** - open the dashboard from the Node-RED editor and
   verify the analysis widgets once the poller and storage are connected.

The service resolves the database path relative to the repository,
independently of the terminal's working directory. Each member uses
their own checkout and local database. The values may differ when the
simulation readings or simulated date differ. For the demo, run
Node-RED, Flask and the simulator on one computer using the same checkout.
A different computer's `127.0.0.1` refers to itself.

## 11. Integration with M1, M2 and M4

### Agreed integration order

[M4's reply in section 8](https://github.com/GSheng05/energy-usage-monitoring/blob/m4-handoff-reply/node-red/M2_CONFIRMATIONS.md#8-m4-confirmation-checklist-doris) confirms all ten decisions.
The reply is on `m4-handoff-reply` and awaits merge into `main`.
Only one member edits `node-red/flows.json` at a time.

1. **M4 edits first.** Prepare the dashboard and SQLite inputs, add the
   forecast and availability display, then upload the changes and notify M2.
2. **M2 takes over after M4's message.** Pull the updated file, import the
   seven staging tabs and connect the links in the [M2 to M4 handoff](../node-red/M2_TO_M4.md).
   Retire M4's old intake in the same edit that enables M2's handler.
3. **M3 verifies the results.** Compare Flask and the dashboard against
   the same stored readings, then check service failure and recovery.
4. **All members** run the joint checks in section 12 before the demo.

M2 and M3 can test the polling flow against Flask in an isolated Node-RED
runtime while M4 works. Keep that test separate from the shared flow file.

### Data flow

```mermaid
flowchart LR
    M1["M1 simulator"] -->|"POST /readings"| M2["M2 ingestion and routing"]
    M2 -->|"Historical and live batches"| DB[("M4 SQLite")]
    M2 -->|"Live data and alerts"| UI["M4 dashboard"]
    DB -->|"Read-only snapshot"| M3["M3 Flask and analysis"]
    M2 -->|"GET /analysis"| M3
    M3 -->|"JSON result"| M2
    M2 -->|"Analysis and availability links"| UI
```

### M1 - simulator

- Maintain the agreed four reading fields, five appliance identifiers,
  UTC timestamps, 15-minute historical intervals and two-minute live
  simulated intervals. Continue reporting appliances even when off.
- Keep 30 complete days of history plus the current partial day, with
  weekday/weekend patterns and no gaps or duplicated interval energy
  at the history-to-live transition.
- Send historical and live batches with their respective
  `?mode=historical` and `?mode=live` parameters.
- Coordinate with M2 and M4 to verify actual stored rows. For the default
  17:30 MYT start, expect 14,755 rows after preload and 14,760 after the
  first live batch at 17:32. Replaying that batch must not increase the
  count. HTTP acceptance alone does not confirm SQLite persistence.

### M2 - ingestion, routing, alerts and polling

- Route both historical and live batches to storage, but only live
  batches to real-time processing and alerts.
- Use the implemented M2-08 polling flow and verify the result and status
  links with M4 as described in section 9.
- Coordinate with M4 before modifying the shared `node-red/flows.json`.
  Keep one active ingestion handler and disable fake readings before
  running the simulator.

### M4 - storage and dashboard

- Keep the agreed `node-red/readings.db` and
  [readings schema](../database/schema.sql), including the composite
  primary key `(timestamp, appliance)`. Ensure replay does not double-count
  energy and preserve the provided `energy_kwh`.
- Connect M2's storage output to SQLite and keep M3's database access
  read-only.
- Receive the four analysis fields through `Analysis in`. Extend
  `Split analysis` to four outputs and add the Estimated 30-day cost (RM)
  widget.
- Show cost and forecast in RM to two decimal places. Display `N/A` for
  missing peak hour or a null forecast, and `RM 0.00` for valid zero
  monetary amounts. Display the supplied tip text.
- Connect `M4 Analysis status in` to show `Unavailable` when the analysis
  service fails, and restore values on recovery without disrupting live
  monitoring or alerts.

### M3 - analysis and joint verification

- Maintain the Flask endpoint, data loader, pure analysis pipeline and
  shared analysis defaults.
- Verify that the database-to-API result matches direct calculation and
  the dashboard. Help diagnose timestamp, incomplete-history or
  availability problems.
- Coordinate any future change to API fields, database schema or simulator
  timing before implementation.

## 12. Joint integration checklist (Phase 10)

### Confirmed or tested separately

- [x] M2 completed all seven [staging flows](../node-red/flows/), including
  Flask polling and the separate availability output (M2-08).
- [x] M4 confirmed all ten decisions on the reply branch linked in section 11.
- [x] M3 tested M2's exported validation function with populated and empty
  HTTP 200 responses and a missing-database HTTP 503 response from Flask.

### Phase 10A - M2 and M3 standalone test

- [x] Run the existing polling flow against the real Flask endpoint in an
  isolated runtime. Check both outputs on success, stop Flask to trigger
  `available: false`, then restart it and verify recovery on the next poll.
- [x] Verify actual startup, scheduled polling, timeout and overlap
  protection, with successful responses matching the four-field contract
  and failed responses never reaching Analysis out.
- [x] Add a repeatable real-service test using disposable flows and data.

**M3 local verification (25 December 2026):** Python 3.13.3, Flask 3.1.3,
Node.js 22.13.0 and Node-RED 5.0.12. M2's existing staging export and
production Flask code were not changed. The test used 14,755 representative
readings generated by the existing analysis fixture and the real SQLite
schema. The full-preload result matched the direct pipeline and HTTP GET.

| Scenario | Observed result |
| --- | --- |
| Startup and automatic polling | HTTP 200, four fields and separate `available: true` |
| Scheduled interval | 9.990 s and 10.018 s |
| Full fixture direct GET | 0.249-0.323 s, under five seconds |
| Insufficient history | Valid cost of RM1.00, null forecast |
| Empty table | Zero cost, N/A peak, no-data tip, null forecast |
| Complete zero-use history | Numeric zero cost and forecast |
| Missing SQLite file | HTTP 503, unavailable, no analysis |
| Unexpected analysis error | HTTP 500, unavailable, no analysis |
| Malformed JSON | Unavailable, no analysis |
| Slow response and overlapping manual trigger | Timeout at 5.068 s, extra trigger skipped |
| Stopped Flask | Connection refused, unavailable, no analysis |
| Restarted Flask | Automatic recovery on the next scheduled poll |

Seven successful polls and five failure polls passed in one 122-second
test. The Python-only regression suites also passed (132 analysis and
42 simulator tests). The deliberately injected test errors are expected
in the logs. M2's runtime helper needed shorter readiness probes for this
test because the HTTP listener can open before flows are ready; this is a
test-only adjustment, not a change to the polling flow. Node-RED also
logged a non-blocking message-property override warning from the HTTP
request node. M2 may review the redundant GET method property separately.

**For M2:** repeat the real-service test with the project dependencies
installed and port 5000 free. Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_flask_integration.py -v
```

This runs the [standalone integration test](../node-red/tests/test_flask_integration.py).
It manages temporary data, Node-RED and Flask itself; do not start the
normal Flask service simultaneously. No shared `flows.json` edits or
dashboard changes are required for this check. The results verify Phase
10A locally; M2 and M4 still need to complete the shared wiring in 10B.

### Phase 10B - Shared system

- [ ] M4 completes the storage and dashboard changes, uploads them and
  tells M2 the shared file is ready.
- [ ] M2 connects the seven tabs, verifies only one `POST /readings`
  handler is active and checks that test injectors are disabled.
- [ ] M1, M2 and M4 verify historical preload persistence, first live
  batch and duplicate replay counts. Historical batches must leave
  live alerts quiet.
- [ ] M2 and M3 verify polling frequency, timeout, overlap protection and
  the four-field success response in the integrated Node-RED runtime.
  Use the Analysis diagnostics output and confirm the dashboard receives
  both the data and availability messages.
- [ ] M2 and M4 verify database errors, HTTP 500, timeout, connection
  failure, malformed JSON and successful recovery. Stop and restart
  Flask to demonstrate that live readings and alerts remain functional.
- [ ] M3 and M4 compare all four dashboard values against Flask and
  the direct pipeline with weekday, weekend and midnight rollover data.
- [ ] M3 and M4 verify empty data, fewer than seven complete historical
  days, and valid zero consumption, including the difference between
  `N/A`, `Unavailable` and `RM 0.00`.
- [ ] All members rehearse the integrated demo and record verification
  evidence before finalising the report and slides.

### Test commands

Run from the repository root after completing section 10.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s analysis/tests -v
.\.venv\Scripts\python.exe -B -m unittest discover -s simulator/tests -t simulator
```

Expected results with the current M3 implementation: 132 analysis tests
and 42 simulator tests passing. M2 can also run the polling tests once
Node-RED dependencies are installed:

```powershell
.\.venv\Scripts\python.exe -B -m unittest node-red/tests/test_analysis_polling.py -v
```

These tests exercise isolated flows with a mock analysis API. They do
not replace the joint verification of the real Flask service, dashboard
and SQLite wiring.
