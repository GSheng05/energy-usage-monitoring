# Handoff: project skeleton

Why the repo is set up the way it is, and what can still change. Last updated 25 Dec 2026.

**Current state:** structure only. No module code is written yet, and `node-red/flows.json` is empty.
Node-RED was test-started with the dashboard and SQLite nodes loaded (Windows, Node.js 22.14).

**Status labels**

- **Fixed**: required by the assignment brief.
- **Agreed**: comes from the group's task distribution plan.
- **Chosen**: picked while setting up the repo. Open to change.
- **Draft**: a proposal the group still needs to confirm.

## Decisions

### 1. Languages: JavaScript (Node-RED), Python, SQL

- **Status:** Node-RED is Fixed; Python and SQL are Agreed
- **Why:** the brief requires Node-RED and a second platform in another language. SQL makes the
  third language, and SQLite needs no database server.
- **Changes:** _none yet_

### 2. One folder per module

- **Status:** Chosen
- **Why:** it matches the task distribution, so it is clear who owns what, members rarely edit the
  same files, and each module can be run and tested alone. It also keeps the object-oriented and
  functional code apart, which makes the paradigms easy to point to in the report.
- **Trade-off:** modules can drift apart, so shared formats are kept in `docs/interfaces.md`.
- **Changes:** _none yet_

### 3. HTTP POST from the simulator to Node-RED

- **Status:** Chosen (the plan allowed MQTT or HTTP)
- **Why:** Node-RED can receive HTTP without extra software, so nobody has to install a broker,
  and it is easy to test by sending a single request.
- **Trade-off:** MQTT is closer to real IoT systems and is a stronger publish/subscribe example.
  With HTTP, the simulator must handle Node-RED being offline.
- **If we switch:** update the simulator's sending code, the Node-RED input node,
  `docs/interfaces.md` and the README, and have everyone set up a broker.
- **Changes:** _none yet_

### 4. Reading format and endpoint

- **Status:** Draft (proposed by M1; M2, M3 and M4 to confirm)
- **What:** `appliance`, `timestamp`, `watts` and `energy_kwh`, sent to `POST /readings` as one reading
  or a list. Details are in [docs/interfaces.md](docs/interfaces.md).
- **Why `energy_kwh`:** bills charge for energy, not power. Sending the energy used since the previous
  reading makes a bill a simple sum, counts short spikes such as a kettle, and stays correct if the
  time between readings changes.
- **Why `timestamp` is the reading time:** with turn-on time, the energy is unknown until the appliance
  turns off, so nothing could update live. The turn-on time can still be found from `watts`.
- **Why JSON and UTC:** JSON is easy to use in both Python and JavaScript. UTC timestamps in ISO 8601
  avoid time zone mix-ups and sort correctly as text.
- **Trade-off:** a lost reading loses its energy from the bill.
- **Watch out:** convert to Malaysia time before working out peak hours or bills.
- **Changes:** 23 Dec 2026: added `energy_kwh`, defined `timestamp`, and allowed lists.
  25 Dec 2026: added `?mode=live` and `?mode=historical`, to match M2's ingestion flow.

### 5. Analysis module in Python

- **Status:** Draft (M3 to confirm)
- **Why:** the plan asks for a functional style but does not name the language. Using Python for both
  the simulator and the analysis allows a direct object-oriented vs functional comparison.
- **Alternative:** JavaScript inside Node-RED, which removes one connection between modules.
- **Changes:** _none yet_

### 6. Node-RED kept as a project inside the repo

- **Status:** Chosen
- **Why:** `npm start` uses this folder instead of each person's own Node-RED setup, so everyone runs
  the same flows. `package.json` and `package-lock.json` give everyone the same node versions.
- **Trade-off:** M2 and M4 share one `flows.json`, which merges badly. Use separate flow tabs and tell
  each other before editing.
- **Changes:** _none yet_

### 7. Dashboard and SQLite packages

- **Status:** Chosen (M4 to confirm)
- **Why:** `@flowfuse/node-red-dashboard` (Dashboard 2.0) replaces the original
  `node-red-dashboard`, which is deprecated. `node-red-node-sqlite` lets flows run SQL directly.
- **Requires:** Node.js 22.9 or later, set by the Node-RED 5 version used here.
- **Changes:** _none yet_

### 8. What Git ignores

- **Status:** Chosen
- **Why:** installed packages and `.db` files are generated and can be rebuilt. Credentials and
  `.env` files must stay out because the repo is public.
- **Watch out:** to share sample data for the demo, commit it as a `.sql` file.
- **Changes:** _none yet_

### 9. Branches and pull requests

- **Status:** Chosen
- **Why:** `main` stays working while everyone builds at the same time, and the history shows who did
  what, which supports the task delegation marks.
- **Changes:** _none yet_

### 10. Simulated time and past data

- **Status:** Draft (proposed by M1; M2, M3 and M4 to confirm)
- **What:** 1 real second = 1 simulated minute, plus 30 days of past data loaded before the demo.
- **Why:** in real time, a 10-minute demo would show 10 minutes of usage. At this speed it shows 10
  hours. A monthly bill needs a month of data, which would take 12 hours even at this speed, so past
  data is generated all at once.
- **Trade-off:** timestamps do not match the real clock, so no module should compare them with the
  current time.
- **Changes:** 25 Dec 2026: past data also covers the current day up to 17:30, where live mode starts,
  so that a short demo shows the evening.

### 11. Prices kept out of the simulator

- **Status:** Draft (M3 to confirm)
- **Why:** the simulator only reports usage, so the tariff can change without touching its code.
- **Changes:** _none yet_

## Open questions

| Question | Who decides | Answer |
| --- | --- | --- |
| Are the reading format, endpoint and timing confirmed? | M2, M3, M4 | M1 agrees |
| What is the SQLite schema? | M4, with M2 and M3 | Proposed: one `readings` table |
| Is the analysis module in Python, and how does Node-RED call it? | M3, M2 | |
| What are the alert thresholds? | M2 | |
| Which electricity tariff is used for cost? | M3 | |
| What is the billing period? | M3, M4 | |
| What format are the analysis results in? | M3, M4 | |

## Change log

When a decision changes, update its **Changes** line above and add a row here.

| Date | Decision | What changed and why | By |
| --- | --- | --- | --- |
| 22 Dec 2026 | All | Initial skeleton | M1 |
| 23 Dec 2026 | 4 | Added `energy_kwh` for bills, defined `timestamp` as the reading time, allowed lists | M1 |
| 23 Dec 2026 | 10, 11 | Added simulated time, 30 days of past data, and prices kept out of the simulator | M1 |
| 25 Dec 2026 | 4 | Readings are labelled live or historical, to match M2's ingestion flow | M1 |
| 25 Dec 2026 | 10 | Live mode starts at 17:30, and past data runs up to that time | M1 |
| 25 Dec 2026 | Simulator | Weekends now differ from weekdays, as M3 asked | M1 |
| | | | |
