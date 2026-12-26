# Node-RED — Event-Driven Processing & Dashboard

Integrated Node-RED runtime for the Energy Usage Monitoring System, combining HTTP reading ingestion, event-driven routing, household power aggregation, stateful threshold and duration alerting, runtime configuration management, analysis API polling, SQLite storage, and the FlowFuse Dashboard UI.

## Prerequisites & Installation

Requires **Node.js >= 22.9** and **Python >= 3.10** (with Flask installed in the repository virtual environment `.venv` for the analysis API).

Install locked Node-RED dependencies once inside `node-red/`:

```powershell
cd node-red
npm ci
```

Create the Python virtual environment once from the repository root (required for the analysis service):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r analysis/requirements.txt
```

## Runtime Architecture: Integrated `flows.json` vs Standalone `flows/`

- **`node-red/flows.json`** is the **authoritative integrated runtime flow** loaded automatically by `npm start`. It contains all 9 tabs (the dashboard and test-data tabs plus all 7 integrated processing tabs) wired together through bidirectional Link nodes, ready to run without manual imports.
- **`node-red/flows/*.json`** stores the **7 modular standalone tab exports** used for focused unit/module testing and readable review. Any logic change should be kept synchronised between the standalone export and `node-red/flows.json` so they do not diverge.

| Standalone Export | Integrated Tab | Responsibility |
| --- | --- | --- |
| `flows/ingestion.json` | `Data Ingestion` | `POST /readings` (`?mode=live` / `?mode=historical`) parsing and atomic validation |
| `flows/routing.json` | `Data Routing` | Routes both modes to `Storage out`, and live batches only to `Live processing out` |
| `flows/aggregation.json` | `Household Power Aggregation` | Stateless complete-batch total power calculation (`totalWatts`) |
| `flows/household_alerts.json` | `Household Power Alerts` | Stateful household power alert (`2000 W` trigger, `90%` / `1800 W` recovery, replay protection) |
| `flows/prolonged_usage.json` | `Prolonged Usage Monitoring` | Independent simulated-time continuous ON duration alerts (`aircon`, `lights`) |
| `flows/configuration.json` | `Alert Configuration` | Centralised in-memory `alertConfig` store with atomic three-field validation |
| `flows/analysis_polling.json` | `Analysis API Polling` | Real-time 10-second `GET http://127.0.0.1:5000/analysis` polling with 5-second timeout and availability status |

## Startup Order & Commands

Run each service in a separate terminal from the repository root (`127.0.0.1` loopback only):

### 1. Start Node-RED (creates `node-red/readings.db` and `readings` table on startup)

```powershell
cd node-red
npm start
```

- **Node-RED Editor:** http://127.0.0.1:1880
- **Live Dashboard:** http://127.0.0.1:1880/dashboard/energy

### 2. Start the Python Analysis Service (read-only access to `node-red/readings.db`)

```powershell
.\.venv\Scripts\python.exe -m analysis.app
```

- **Analysis Endpoint:** http://127.0.0.1:5000/analysis (returns HTTP `200` on empty or populated DB, HTTP `503` if `readings.db` is missing/unreadable)

### 3. Start the Python Appliance Simulator

```powershell
.\.venv\Scripts\python.exe simulator/main.py
```

- Preloads 30 full historical days plus the current day up to 17:30 MYT (`14,755` rows via `?mode=historical`), then streams live 5-appliance batches every 2 simulated minutes (`?mode=live`).
- Optional flags: `--start 2026-12-25T17:30 --past-days 30 --speed 1 --seed 0 --url http://127.0.0.1:1880/readings`.

## Alert Configuration Defaults

Thresholds are managed in memory (`alertConfig` global context) and editable live from the dashboard **Alert settings** form (defaults restore on full Node-RED restart):

| Setting | Default | Rule |
| --- | --- | --- |
| `powerThresholdW` | `2000` W | Trigger `active` when `totalWatts > powerThresholdW`; recover at `<= 90%` (`1800 W` default, fixed ratio) |
| `airconDurationMin` | `240` min | Continuous simulated-time `aircon` operation (`watts > 0`) |
| `lightsDurationMin` | `180` min | Continuous simulated-time `lights` operation (`watts > 0`) |

All three positive numeric values must be submitted together; invalid edits are rejected atomically while preserving the previous effective settings.

## Safe Demonstration Database Preparation

- Keep the legacy fake-data inject node **`Every 2 s`** (on the `Test data` tab) **disabled** — its 3-appliance payload does not match the 5-appliance live contract.
- Because SQLite enforces `PRIMARY KEY (timestamp, appliance)` with `INSERT OR IGNORE`, re-running the simulator with the same `--start` timestamp will not duplicate rows.
- To prepare a clean demonstration run without affecting earlier data:
  1. Stop the simulator, analysis service, and Node-RED.
  2. Back up or move any existing `node-red/readings.db` (if you want to keep it), or remove the old demo `node-red/readings.db`.
  3. Start Node-RED first so the startup `1. Create table` node creates a fresh empty `readings.db`, then start the analysis service and simulator in order.
- Never commit `readings.db`, credentials (`flows_cred.json`), or local runtime settings; all are excluded by `.gitignore`. Do not put passwords or API keys in Function nodes.

## Automated Testing

The Node-RED automated suite contains **308 tests** across **10 test modules** under `node-red/tests/`.

### Prerequisites & Runtime Isolation

- **Node-RED dependencies:** Install locked Node-RED packages once via `npm ci` inside `node-red/` (provides `node-red`, `@flowfuse/node-red-dashboard`, and `node-red-node-sqlite`).
- **Python virtual environment:** Use the repository `.venv` with `analysis/requirements.txt` installed (`Flask>=3.0.3,<4`), which is required by `test_flask_integration.py` and the analysis test suite.
- **Port `5000` availability:** `test_flask_integration.py` starts the real Flask analysis service on `http://127.0.0.1:5000`; stop any running local analysis server before executing it or the complete regression discovery.
- **Isolated runtimes and temporary databases:** Node-RED tests run in isolated runtimes using temporary user directories. Integration tests that require SQLite use temporary databases to protect existing local data. Temporary resources are cleaned up after testing.

### Node-RED Test Suite Breakdown (308 Tests)

| Test Module | Scope | Tests | Notes |
| --- | --- | ---: | --- |
| `node-red/tests/test_ingestion.py` | `POST /readings` parsing, mode checks, and atomic validation | 46 | Standalone `Data Ingestion` flow |
| `node-red/tests/test_routing.py` | Live and historical batch routing and branch isolation | 20 | Standalone `Data Ingestion` + `Data Routing` |
| `node-red/tests/test_aggregation.py` | Stateless complete-batch household power totals (`totalWatts`) | 29 | Standalone flows through `Household Power Aggregation` |
| `node-red/tests/test_household_alerts.py` | Threshold alerting (`2000 W`), `90%` hysteresis, and replay protection | 38 | Standalone flows through `Household Power Alerts` |
| `node-red/tests/test_prolonged_usage.py` | Independent simulated-time `aircon` and `lights` duration alerts | 46 | Standalone flows through `Prolonged Usage Monitoring` |
| `node-red/tests/test_configuration.py` | Runtime `alertConfig` startup, atomic validation, and alert integration | 42 | Standalone flows through `Alert Configuration` |
| `node-red/tests/test_analysis_polling.py` | 10 s real-time polling, 5 s timeout, locking, validation, and recovery | 50 | All 7 standalone flows (`~40 s`, includes real 10 s / 5 s timing checks) |
| `node-red/tests/test_system_integration.py` | Integrated `flows.json`, SQLite, simulator preload/replay, and dashboard | 35 | Shared runtime (`~20 s`, isolated temp `readings.db`) |
| `node-red/tests/test_flask_integration.py` | Standalone `Analysis API Polling` against real Flask `analysis/app.py` | 1 | Real `127.0.0.1:5000` polling, outage, and recovery (`~2 min`) |
| `node-red/tests/test_shared_flask_integration.py` | Real simulator, shared flow, SQLite and real Flask | 1 | Temporary database, free local ports, scheduled polls, widget inputs and recovery |
| **Total** | **Complete Node-RED regression suite** | **308** | **Includes the scheduled Phase 10B scenario** |

The Phase 10B test is implemented. Its complete live execution and the
full 308-test run remain pending; the offline verification and earlier
regression results are recorded in [M3's handoff](../analysis/handoff.md#phase-10b---shared-system).
The test captures the dashboard widget inputs and checks the dashboard's
HTTP route. Final visual inspection remains part of the demo rehearsal.

### Test Commands

Run all commands from the repository root using the project virtual environment:

```powershell
# Complete Node-RED regression suite (308 tests; requires port 5000 free)
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -v

# Targeted Node-RED integration suites
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_system_integration.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_shared_flask_integration.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_flask_integration.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s node-red/tests -p test_analysis_polling.py -v

# Simulator suite (42 tests, ~7 s)
.\.venv\Scripts\python.exe -B -m unittest discover -s simulator/tests -t simulator -v

# Analysis module and Flask API suite (132 tests, ~11 s)
.\.venv\Scripts\python.exe -B -m unittest discover -s analysis/tests -v
```
