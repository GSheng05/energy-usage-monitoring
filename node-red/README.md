# Node-RED — Event-Driven Processing & Dashboard

Run `npm ci` (or `npm install`) once inside `node-red/`, then `npm start`, and open http://127.0.0.1:1880.

Clicking **Deploy** saves your work to `flows.json`, which is the shared runtime flow to commit. The dashboard and SQLite nodes are already listed in `package.json`, so everyone gets the same versions.

## Standalone Processing Modules (`node-red/flows/`)

Before shared integration into `flows.json`, the event-driven processing modules are maintained as importable standalone tabs under `node-red/flows/`:

| File | Flow Tab | Responsibility |
| --- | --- | --- |
| `flows/ingestion.json` | `Data Ingestion` | `POST /readings` parsing, mode validation (`live` / `historical`) and atomic batch validation |
| `flows/routing.json` | `Data Routing` | Deterministic routing to `Storage out` (both modes) and `Live processing out` (live only) |
| `flows/aggregation.json` | `Household Power Aggregation` | Stateless complete-batch total power calculation (`totalWatts`) |
| `flows/household_alerts.json` | `Household Power Alerts` | Stateful threshold alerting (`2000 W` default), `90%` hysteresis (`1800 W`) and replay protection |
| `flows/prolonged_usage.json` | `Prolonged Usage Monitoring` | Independent simulated-time continuous ON duration alerts for `aircon` (`240 min`) and `lights` (`180 min`) |
| `flows/configuration.json` | `Alert Configuration` | Centralised in-memory `alertConfig` management with atomic three-field validation |
| `flows/analysis_polling.json` | `Analysis API Polling` | Real-time 10-second `GET http://127.0.0.1:5000/analysis` polling, 5-second timeout and availability status |

Run the automated Node-RED regression suite from the repository root:

```powershell
python -m unittest discover -s node-red/tests -v
```

Do not put passwords or keys in function nodes: this repo is public. Node-RED's own credentials file is ignored by Git.
