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

Requires Node.js 22.9 or later and Python 3.

```
git clone https://github.com/GSheng05/energy-usage-monitoring.git
cd energy-usage-monitoring/node-red
npm install
npm start
```

The Node-RED editor opens at http://localhost:1880. Then, in a second terminal, start the simulator:

```
cd energy-usage-monitoring/simulator
python main.py
```

See [the simulator README](simulator/README.md) for its options and how to reset the data.

## Working together

1. Read [docs/interfaces.md](docs/interfaces.md) before coding against another module.
2. Work on a branch such as `simulator` or `dashboard`, then open a pull request into `main`.
3. `node-red/flows.json` is one file shared by M2 and M4, and it merges badly. Keep to your own
   flow tab, pull before editing, and tell each other when you are changing it.
