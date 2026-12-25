# Energy Usage Monitoring

CPT316 Assignment 2, project scope 1: clean energy generation or energy usage monitoring.

A Python simulator generates appliance power readings, Node-RED processes them live, and a
dashboard shows usage, alerts and cost insights.

## Architecture

```mermaid
flowchart LR
    S["Python simulator<br/>(object-oriented)"] -->|HTTP POST /readings| N["Node-RED flows<br/>(event-driven JavaScript)"]
    N --> D[(SQLite)]
    N --> U[Dashboard and alerts]
    N <--> A["Analysis module<br/>(functional)"]
```

## Languages and paradigms

| Language | Used for | Paradigm |
| --- | --- | --- |
| JavaScript (Node-RED) | Ingesting readings, alerts, dashboard | Event-driven |
| Python | Appliance simulator | Object-oriented |
| Python | Cost, peak hours, saving tips, forecast | Functional |
| SQL (SQLite) | Storing and querying readings | Declarative |

## Structure

| Folder | Contents | Owner |
| --- | --- | --- |
| `simulator/` | Python appliance simulator | M1 |
| `node-red/` | Node-RED project and exported flows | M2 (ingest, alerts), M4 (dashboard) |
| `analysis/` | Functional analysis module | M3 |
| `database/` | SQLite schema and queries | M4 |
| `docs/` | Interfaces shared between modules | All |
| `report/` | Final report (PDF) | M4 compiles |
| `slides/` | Presentation slides | M4 compiles |

The reasons behind this setup, and what is still open to change, are in [handoff.md](handoff.md).

## Setup

Requires Node.js 22.9 or later and Python 3.10 or later for the complete system.

### Python setup (once per checkout)

Run from the repository root using Windows PowerShell. If you have not cloned
the repository yet:

```powershell
git clone https://github.com/GSheng05/energy-usage-monitoring.git
cd energy-usage-monitoring
```

Check that `python` points to a Python 3.10+ installation with `venv` and
`ensurepip` available, then create the shared local environment and install
the Python dependencies (package-index access is required for the initial
installation unless the dependencies are already available locally):

```powershell
python --version
python -c "import sys, venv, ensurepip; print(sys.executable)"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r analysis/requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

If `python` resolves to the wrong installation, use
`py -3 -m venv .venv` if the Windows Python launcher is available and
selects a compatible Python. Otherwise, run the chosen interpreter's
full executable path with `-m venv .venv` once. After creation, the
project-relative commands work without searching for the interpreter again,
installing Flask globally or manually activating the environment.

Select `.venv/Scripts/python.exe` using **Python: Select Interpreter**
in VS Code to use the project environment for editing and debugging.
The `.venv/` directory is ignored by Git. Each member creates their own
environment rather than copying or committing it. Re-run the dependency
installation when `analysis/requirements.txt` changes.

On macOS/Linux, use `python3 -m venv .venv` and replace
`.\.venv\Scripts\python.exe` in the commands below with
`./.venv/bin/python`.

### Run the services

Use separate terminals, starting from the repository root in each.

1. Start Node-RED (install dependencies on first setup).

   ```powershell
   cd node-red
   npm install
   npm start
   ```

   The editor opens at http://localhost:1880. Disable the fake readings
   before running the actual simulator.

2. Start the simulator using the project Python environment.

   ```powershell
   .\.venv\Scripts\python.exe simulator/main.py
   ```

3. Start the analysis service.

   ```powershell
   .\.venv\Scripts\python.exe -m analysis.app
   ```

   Open http://127.0.0.1:5000/analysis to check its JSON output. The service
   reads the local SQLite database and returns HTTP 503 if it is unavailable.

See [the simulator README](simulator/README.md) for its options and how to reset the data,
and [the analysis README](analysis/README.md) for API details and tests.
Shared Node-RED analysis wiring is tracked in the
[M3 implementation plan](analysis/M3_IMPLEMENTATION_PLAN.md).

## Working together

1. Read [docs/interfaces.md](docs/interfaces.md) before coding against another module.
2. Work on a branch such as `simulator` or `dashboard`, then open a pull request into `main`.
3. `node-red/flows.json` is one file shared by M2 and M4, and it merges badly. Keep to your own
   flow tab, pull before editing, and tell each other when you are changing it.
