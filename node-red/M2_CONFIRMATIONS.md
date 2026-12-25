# M2 — Node-RED Integration Handoff and Confirmation Checklist

Kee Chun Shang (M2) · Updated 25 December 2026 · Based on `main` at `6982924`

This document records M2's confirmed interfaces with M1 and M3, current implementation status, revised alert configuration defaults, and remaining integration items awaiting M4 confirmation. **The full system is not yet integrated into the shared [flows.json](flows.json).**

**Status labels used in this document:**

- **Implemented and independently verified** — code and automated tests exist and passed independent verification.
- **Design confirmed, implementation pending** — interface or behaviour is decided, but the Node-RED flow is not built yet.
- **Awaiting teammate confirmation** — requires explicit reply before shared integration.

---

## 1. Implementation status

| Milestone | Scope | Files | Status |
| --- | --- | --- | --- |
| M2-02 | HTTP ingestion and input validation (`Data Ingestion`) | [flows/ingestion.json](flows/ingestion.json), [tests/test_ingestion.py](tests/test_ingestion.py) | **Implemented and independently verified** (46/46 tests; merged through PR #7) |
| M2-03 | Live and historical data routing (`Data Routing`) | [flows/routing.json](flows/routing.json), [tests/test_routing.py](tests/test_routing.py) | **Implemented and independently verified locally** (20/20 routing + 46/46 ingestion tests) |
| M2-04 | Stateless household power aggregation | Planned staging flow | **Design confirmed, implementation pending** |
| M2-05 | Household alert engine, hysteresis, recovery and duplicate/out-of-order alert-state protection | Planned staging flow | **Design confirmed, implementation pending** |
| M2-06 | Prolonged appliance usage detection (`aircon`, `lights`) | Planned staging flow | **Design confirmed, implementation pending** |
| M2-07 | Dashboard threshold configuration management | Planned staging flow | **Design confirmed, implementation pending** (UI controls awaiting M4) |
| M2-08 | M3 analysis API polling and availability status | Planned staging flow | **Design confirmed, implementation pending** |
| M2-09 | M4 dashboard and SQLite integration into shared [flows.json](flows.json) | [flows.json](flows.json) | **Awaiting teammate confirmation** (M4) |
| M2-10 | Contextual power spike explanation *(secondary feature)* | Planned staging flow | **Design confirmed, implementation pending** |
| M2-11 | Automated testing consolidation | `node-red/tests/` | **Design confirmed, implementation pending** |
| M2-12 | Presentation demonstration scenarios | Controlled test/demo scenarios | **Design confirmed, implementation pending** |
| M2-13 | Full integration and final verification | End-to-end system | **Awaiting teammate confirmation** and upstream modules |

Daily energy budgeting remains deferred.

---

## 2. Confirmed simulator interface

**Status:** Interface confirmed with M1 ([M1_HANDOFF.md](../simulator/M1_HANDOFF.md), [interfaces.md](../docs/interfaces.md)); M2 ingestion is **implemented and independently verified** (merged in PR #7).

M2 accepts the four reading fields (`appliance`, `timestamp`, `watts`, `energy_kwh`), five supported appliance identifiers (`fridge`, `aircon`, `lights`, `washing_machine`, `kettle`), UTC ISO 8601 timestamps ending in `Z`, two-minute live sampling interval, 30 full days plus current day up to 17:30 MYT of 15-minute history, off-state reporting (`watts: 0`), and interval `energy_kwh` preserved verbatim even when `watts` is `0`.

- **Base URL and headers:** `http://127.0.0.1:1880` with `Content-Type: application/json` (use `127.0.0.1` rather than `localhost` in code on Windows).
- **Live mode (`POST /readings?mode=live` or plain `POST /readings`):** Requires a JSON array of exactly five readings — each supported appliance appearing once, all sharing one identical UTC timestamp. Missing `mode` defaults to `live`, so a single reading sent to plain `/readings` fails validation with HTTP `400`.
- **Historical mode (`POST /readings?mode=historical`):** Accepts either a single valid reading object or a non-empty variable-sized array (M1 preloads one list per day).
- **Invalid modes:** Empty, repeated, wrong-case, or unsupported `mode` parameters return HTTP `400`.

### Example controlled live batch (3,730 W)

```json
[
  {"appliance": "fridge", "timestamp": "2026-12-22T12:02:00Z", "watts": 150, "energy_kwh": 0.005},
  {"appliance": "aircon", "timestamp": "2026-12-22T12:02:00Z", "watts": 1300, "energy_kwh": 0.043},
  {"appliance": "lights", "timestamp": "2026-12-22T12:02:00Z", "watts": 80, "energy_kwh": 0.003},
  {"appliance": "washing_machine", "timestamp": "2026-12-22T12:02:00Z", "watts": 0, "energy_kwh": 0},
  {"appliance": "kettle", "timestamp": "2026-12-22T12:02:00Z", "watts": 2200, "energy_kwh": 0.073}
]
```

### Atomic HTTP response contract

M2 validates every record before routing anything. One invalid record rejects the entire request.

| HTTP result | Example response | Meaning |
| --- | --- | --- |
| `200` | `{"status": "accepted", "count": 5}` | Validated and accepted for downstream routing. Does **not** guarantee completed SQLite persistence. |
| `400` | `{"status": "rejected", "errors": [{"index": 3, "appliance": "washing_machine", "field": "watts", "reason": "Must be a finite non-negative number"}]}` | Rejected atomically; zero storage writes, dashboard updates or alerts. Indices are zero-based. M1 does not resend after `400`. |

---

## 3. Live and historical data routing

**Status:** **Implemented and independently verified locally** (M2-03 on `m2-flows`; not yet merged into shared [flows.json](flows.json)).

Accepted requests emit one internal batch message (`{payload: [...], mode, readingCount}`, stripped of HTTP `req`/`res`/`headers`/`cookies`) from `Validated readings out` (`m2_ing_validated_out`) into `M2 - Routing` (`Validated readings in`):

- **Historical mode:** Routes the intact array once to `M2 Storage out` only. Emits zero messages to live processing, never updates live totals or dashboard charts, and never starts or triggers alert timers.
- **Live mode:** Routes the intact five-appliance array once to `M2 Storage out` and once to `M2 Live processing out` as an isolated clone so downstream mutation on one branch cannot affect the other.
- **Internal contract guard:** Malformed internal messages are dropped to controlled diagnostics and never forwarded to either output branch.

---

## 4. Household aggregation contract

**Status:** **Design confirmed, implementation pending** (M2-04, strictly stateless); M4 dashboard wiring **awaiting teammate confirmation** (M2-09).

For each validated five-appliance live batch received from `M2 Live processing out`, M2-04 performs a **stateless** aggregation — computing the household total power once (`totalWatts = sum(r.watts)`) with no previous-reading storage, replay history, or alert state — and emits a single message via `M2 Live readings out` to M4's `Live readings in`:

```json
{
  "timestamp": "2026-12-22T12:02:00Z",
  "totalWatts": 3730,
  "readings": [
    {"appliance": "fridge", "timestamp": "2026-12-22T12:02:00Z", "watts": 150, "energy_kwh": 0.005},
    {"appliance": "aircon", "timestamp": "2026-12-22T12:02:00Z", "watts": 1300, "energy_kwh": 0.043},
    {"appliance": "lights", "timestamp": "2026-12-22T12:02:00Z", "watts": 80, "energy_kwh": 0.003},
    {"appliance": "washing_machine", "timestamp": "2026-12-22T12:02:00Z", "watts": 0, "energy_kwh": 0},
    {"appliance": "kettle", "timestamp": "2026-12-22T12:02:00Z", "watts": 2200, "energy_kwh": 0.073}
  ]
}
```

This sends `totalWatts` straight to the `Total now` gauge once per tick and splits `readings` for the `Watts chart` only, avoiding intermediate per-reading gauge updates from M4's existing `Total watts` node (`m4f3`).

---

## 5. Alert management

**Status:** **Design confirmed, implementation pending** (M2-05 household alert engine, hysteresis, recovery and duplicate/out-of-order alert-state protection; M2-06 prolonged appliance usage detection; M2-10 contextual power spike explanation as a secondary feature).

All thresholds below are **demonstration settings, not electrical safety limits**. Configuration is stored in memory and restores defaults on Node-RED restart. Daily energy budgeting remains deferred.

### Approved default settings

| Setting | Default value | Notes |
| --- | --- | --- |
| Household power threshold (`powerThresholdW`) | `2000 W` | Revised from `3000 W` to accommodate M1's normal simulated household behaviour, where the highest expected total is approximately `2430 W` (kettle `2200 W` + fridge `150 W` + lights `80 W`). |
| Recovery ratio | `90%` (fixed) | Prevents alert flapping near the threshold boundary. |
| Default recovery threshold | `1800 W` | `2000 W × 0.90`. |
| Air conditioner duration (`airconDurationMin`) | `240` simulated minutes | Continuous `aircon` operation (`watts > 0`). |
| Lights duration (`lightsDurationMin`) | `180` simulated minutes | Continuous `lights` operation (`watts > 0`). |

### Household power alert rules

- **Trigger:** Emit one `active` alert when `totalWatts > powerThresholdW` (from normal state, `totalWatts === 2000` does not trigger).
- **Recover:** Emit one `recovered` notification when `totalWatts <= powerThresholdW * 0.9` (default `<= 1800 W`).
- **Hysteresis band:** Between `powerThresholdW * 0.9` and `powerThresholdW` (default `1800 < totalWatts <= 2000`), preserve the current alert state without repeating warnings or recovering early.
- **Edge-triggered notifications:** Emit alert messages only on state transitions (`normal → active`, `active → recovered`).

Example alert payload (using the 3,730 W controlled test batch against the 2,000 W default threshold):

```json
{
  "rule": "household",
  "state": "active",
  "timestamp": "2026-12-22T12:02:00Z",
  "message": "Household power 3730 W exceeds 2000 W"
}
```

### Prolonged appliance duration rules

- Monitor `aircon` and `lights` independently using **simulated timestamps** from live readings (never the real system clock).
- Track continuous operation while `watts > 0`. Changes between positive power levels (for example, `aircon` stepping from `1300 W` to `700 W`) keep the timer running.
- Emit one `active` warning per appliance upon reaching its configured duration limit (`240` or `180` simulated minutes).
- Reset the timer and emit one `recovered` notification (if active) when the appliance switches off (`watts === 0`).

---

## 6. Dashboard configuration

**Status:** **Design confirmed, implementation pending** (M2-07); dashboard controls **awaiting teammate confirmation** (M4, integrated in M2-09).

- Users can adjust all three positive thresholds (`powerThresholdW`, `airconDurationMin`, `lightsDurationMin`) from the dashboard without redeploying Node-RED.
- M4 sends all three values together via `M4 Configuration out` → `M2 Configuration in`:

```json
{
  "powerThresholdW": 2000,
  "airconDurationMin": 240,
  "lightsDurationMin": 180
}
```

- M2 validates every edit, applies valid settings in memory, retains previous effective settings on invalid input (such as negative, zero, missing or non-numeric values), and emits `{accepted, settings, error}` via `M2 Configuration status out` → `M4 Configuration status in` at startup and after each edit.
- Configuration is in-memory only; defaults (`2000 W`, `240 min`, `180 min`) restore automatically on restart.

---

## 7. Analysis integration

**Status:** **M2 accepts M3's seven proposed integration decisions and API contract (25 December 2026)** ([M3_CONFIRMATIONS.md](../analysis/M3_CONFIRMATIONS.md)); M2 polling flow (M2-08) and M3 Flask HTTP service **implementation pending**.

- **Endpoint and schedule:** M2 polls `GET http://127.0.0.1:5000/analysis` every **10 real seconds** (using real time, independent of simulated speed). Applying a **5-second** timeout and skipping overlapping requests are M2 implementation decisions.
- **Ownership:** M3 owns historical cost, peak hour, 30-day forecast, and saving tips; M2 owns real-time threshold and duration alerts and the Node-RED polling flow.
- **Confirmed success payload fields:** `cost` (number), `peakHour` (string), `tip` (string), `forecast` (number or `null`).
- **Confirmed empty-dataset response semantics** (equivalent descriptive no-data tip wording is acceptable):

```json
{
  "cost": 0,
  "peakHour": "N/A",
  "tip": "No readings available",
  "forecast": null
}
```

- **Status and failure handling:**
  - **HTTP `200`:** Validate response structure and forward to `M4 Analysis in` (`M2 Analysis out`), plus `{"available": true}` on `M2 Analysis status out`. A valid zero-cost result (`RM 0.00`) remains displayable and distinct from an unavailable service.
  - **HTTP `503`, HTTP `500`, timeout, connection failure, or malformed payload:** Do not pass error bodies to `Split analysis`; emit `{"available": false}` on `M2 Analysis status out`, keep live monitoring and alerts running, and retry automatically on the next scheduled poll.

---

## 8. M4 confirmation checklist (Doris)

**Already settled (no re-confirmation needed):** M4 has already confirmed the resolved database path (`node-red/readings.db`), the `readings` schema in [database/schema.sql](../database/schema.sql) with composite primary key `(timestamp, appliance)`, M3 direct read-only SQLite access, MYT day/hour grouping, and the four analysis output fields (`cost`, `peakHour`, `tip`, `forecast`) in [M3_CONFIRMATIONS.md](../analysis/M3_CONFIRMATIONS.md).

**Awaiting M4 confirmation before merging M2 flows into shared [flows.json](flows.json):**

- [x] **1. HTTP ingestion ownership:** Transfer ownership of `POST /readings` input, validation and HTTP response handling to M2.
- [x] **2. Retire duplicate route:** Retire M4's existing `POST /readings` handler (`a3a3109b6ca0def8`, `m4f1`, `c820534bbd4707f7`) in the same coordinated edit so only one `POST /readings` handler remains active.
- [x] **3. SQLite storage input:** Wire M4's `Prepare insert` (`m4f2`) behind a new `Storage in` Link In node receiving complete validated reading arrays from `M2 Storage out`.
- [x] **4. Precomputed household totals:** Wire a new `Live readings in` Link In node receiving `{timestamp, readings, totalWatts}` from `M2 Live readings out`; feed `totalWatts` directly to the `Total now` gauge (`m4ga`), split `readings` for `Watts chart` (`m4ch`), and bypass `Total watts` (`m4f3`).
- [x] **5. Alert and recovery display:** Retain `Alerts in` (`451bccda07160538`) and display both `active` and `recovered` notifications (M2 preserves `msg.payload.message` for compatibility with `Read alert` `m4f7`).
- [x] **6. Threshold controls:** Provide three configurable dashboard controls (`powerThresholdW`, `airconDurationMin`, `lightsDurationMin`) sending updates via `M4 Configuration out`.
- [x] **7. Configuration acknowledgement:** Wire `M4 Configuration status in` to display effective settings and validation errors from `M2 Configuration status out` at startup and after edits, without feeding status messages back as edits.
- [x] **8. Analysis availability status:** Wire `M4 Analysis status in` to display `Unavailable` when `{"available": false}` arrives from `M2 Analysis status out`, keeping valid `RM 0.00` distinct and preventing error payloads from reaching `Split analysis` (`m4f6`).
- [x] **9. Disable automatic fake readings:** Disable `Every 2 s` (`m4i7` on `Test data`) and start from an isolated/clean `readings.db` before running M1's simulator.
- [x] **10. Coordinated `flows.json` editing:** Agree on one editor at a time when integrating M2 tabs and M4 dashboard updates into shared [flows.json](flows.json).

**M4 reply (Doris, 25 December 2026):** Confirmed all ten items. The dashboard side is not built yet.

| Item | Answer |
| --- | --- |
| 1-2. `POST /readings` | Yes, M2 takes over. Remove my old handler in the same edit that adds the M2 flows. |
| 3. Storage | Yes, I will add `M4 Storage in` before `Prepare insert`. |
| 4. Live totals | Yes, I will use `totalWatts` for the gauge and split `readings` for the chart only. |
| 5. Alerts | Yes, I will show active and recovered messages, with household, aircon and lights visible together. |
| 6-7. Settings | Yes, I will add the three controls, and show the current settings and any error. |
| 8. Analysis status | Yes, I will show "Unavailable" when `available` is false, and add the forecast box. |
| 9. Fake readings | Yes, I will disable `Every 2 s`. We start the demo with a clean `readings.db`. |
| 10. Editing `flows.json` | Yes, one editor at a time. I will edit first and upload the dashboard side. Please wait for my message, then import the M2 tabs and connect the links. |

### Proposed Link node interfaces

| Sender | Receiver | Payload and action |
| --- | --- | --- |
| `M2 Storage out` | `M4 Storage in` | Array of validated reading records in both `live` and `historical` modes. Feed directly to `Prepare insert` (`m4f2`). |
| `M2 Live readings out` | `M4 Live readings in` | `{timestamp, readings, totalWatts}` for `live` mode only. Send `totalWatts` straight to `Total now` gauge (`m4ga`); split `readings` for `Watts chart` (`m4ch`). |
| `M2 Alerts out` | `M4 Alerts in` | `{"rule": "household", "state": "active", "timestamp": "2026-12-22T12:02:00Z", "message": "Household power 3730 W exceeds 2000 W"}`. Rules: `household`, `aircon`, `lights`; states: `active`, `recovered`. |
| `M2 Analysis out` | `M4 Analysis in` | Valid M3 HTTP `200` success object (`{cost, peakHour, tip, forecast}`) only. Format `cost` and `forecast` in RM; display `null` forecast as `N/A`. |
| `M2 Analysis status out` | `M4 Analysis status in` | `{"available": false}` on failure; `{"available": true}` on valid HTTP `200` poll. Mark stale analysis widgets unavailable without feeding errors to `Split analysis`. |
| `M4 Configuration out` | `M2 Configuration in` | `{"powerThresholdW": 2000, "airconDurationMin": 240, "lightsDurationMin": 180}`. Send all three positive numbers together. |
| `M2 Configuration status out` | `M4 Configuration status in` | `{accepted, settings, error}` emitted at startup and after each edit. Avoid feeding status updates back into `M4 Configuration out`. |

---

## 9. Integration testing and edge cases

### Key integration edge cases

- **Historical isolation (verified in M2-03 routing):** Historical readings (`?mode=historical`) must never trigger live alerts, duration timers, or live gauge/chart updates.
- **Queued live replay after reconnection (upcoming implementation requirement in M2-05 / M2-06):** If Node-RED goes offline, M1 buffers missed live batches and replays them rapidly as `mode=live` upon reconnection. Alert-state management in M2-05 (household alert state) and M2-06 (duration timers) — keeping M2-04 strictly stateless — must safely handle duplicate and out-of-order timestamps without corrupting timers or firing spurious transitions.
- **SQLite deduplication:** SQLite's composite `PRIMARY KEY (timestamp, appliance)` with `INSERT OR IGNORE` prevents duplicate persisted readings on retry/replay.
- **Persistence vs HTTP acceptance:** HTTP `200 {"status": "accepted", "count": N}` confirms validation and handoff to routing; it does not guarantee SQLite write completion. Integration checks must inspect SQLite rows separately from HTTP responses.
- **Expected preload and live counts:** M1's default historical preload sends **14,755** rows (30 full days = 14,400 rows + partial current day up to 17:30 MYT = 355 rows). The first subsequent live batch (17:32 MYT, 5 appliances) brings the database total to **14,760** rows. Replaying that same persisted batch must leave the row count unchanged at **14,760**.
- **Clock separation:** Use **simulated timestamps** for consumption periods and appliance duration calculations; use **real wall-clock time** for the 10-second analysis API polling schedule.

### Planned end-to-end verification matrix

| Scenario | Expected result | Status |
| --- | --- | --- |
| Send 3,730 W controlled live batch (`?mode=live`) | HTTP `200 {"status": "accepted", "count": 5}`; gauge shows `3,730 W` once; one household `active` warning against `2,000 W` default. | Ingestion & routing verified (M2-02/M2-03); aggregation pending M2-04; alert pending M2-05 |
| Normal M1 evening peak (~`2,430 W`, kettle + fridge + lights) | Triggers one household `active` warning under `2,000 W` default; recovers once total drops to `<= 1,800 W`. | Pending M2-05 |
| Send successive live totals of `3,730 W`, `1,900 W`, and `1,800 W` after warning | No repeat warning at `3,730 W` or `1,900 W`, no early recovery at `1,900 W`, then one `recovered` event at `1,800 W`. From normal, exactly `2,000 W` does not trigger. | Pending M2-05 |
| Keep `aircon` on for `240` simulated minutes or `lights` on for `180` | Warn once per appliance at its limit. Positive power-level changes keep the timer running; switching off (`0 W`) resets it and clears active warning. | Pending M2-06 |
| Send historical preload (`14,755` rows), then first live batch, then replay same live batch | Historical data leaves live totals/timers/alerts untouched; SQLite reaches `14,755`, then `14,760`, and remains `14,760` after replay. | Routing verified (M2-03); SQLite/dashboard integration pending M2-09 and M2-13 |
| Omit one live appliance or duplicate an appliance | Reject entire request atomically with HTTP `400`; zero storage or live events. | Verified (M2-02 & M2-03) |
| Apply valid threshold edit, then submit a negative limit | Valid edit takes effect immediately without redeployment; invalid edit is rejected and previous effective setting is preserved. | Pending M2-07 |
| Stop and restart Flask analysis service | Dashboard marks analysis `Unavailable` while live alerts continue; restores analysis automatically on next successful `200` poll. | Pending M2-08 |

---

## 10. Change log

| Date | Summary of changes | By |
| --- | --- | --- |
| 24 Dec 2026 | Initial M2 integration checklist drafted against `main` (`1a6ad98`) with 3,000 W / 2,700 W proposed defaults. | M2 |
| 25 Dec 2026 | Updated against `main` (`6982924`): recorded M1 simulator and M3 analysis confirmations; updated implementation status for PR #7 (M2-02) and local M2-03 routing; revised default household alert threshold to `2000 W` (`1800 W` recovery at 90%) for M1's ~`2430 W` max total; refined M4 checklist and sender/receiver Link table; added preload/replay (`14,755` → `14,760`), clock-separation, and out-of-order replay edge cases. | M2 |
