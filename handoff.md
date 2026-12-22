# Handoff: project skeleton

Why the repo is set up the way it is, and what can still change. Last updated 22 Dec 2026.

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

- **Status:** Draft
- **Why:** `appliance`, `timestamp` and `watts` come from the plan. JSON is easy to use in both Python
  and JavaScript. UTC timestamps in ISO 8601 avoid time zone mix-ups and sort correctly as text.
  `POST /readings` is a placeholder name.
- **Watch out:** convert to local time before working out peak hours.
- **Changes:** _none yet_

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

## Open questions

| Question | Who decides | Answer |
| --- | --- | --- |
| Is `POST /readings` the final endpoint, and what does it return? | M1, M2 | |
| How often does the simulator send readings? | M1, M2 | |
| What is the SQLite schema? | M4, with M2 and M3 | |
| Is the analysis module in Python, and how does Node-RED call it? | M3, M2 | |
| What are the alert thresholds? | M2 | |
| Which electricity tariff is used for cost? | M3 | |

## Change log

When a decision changes, update its **Changes** line above and add a row here.

| Date | Decision | What changed and why | By |
| --- | --- | --- | --- |
| 22 Dec 2026 | All | Initial skeleton | M1 |
| | | | |
