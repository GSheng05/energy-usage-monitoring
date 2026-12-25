# M2 to M4 — Dashboard and SQLite integration

Hi Doris, all seven M2 flows are ready for integration. Please review the [ten items in Section 8 on main](https://github.com/GSheng05/energy-usage-monitoring/blob/main/node-red/M2_CONFIRMATIONS.md#8-m4-confirmation-checklist-doris) and confirm the wiring below. Please let me know when you can hand over editing of `flows.json` so we can work on it one at a time.

## Proposed connections

Use the Link node names in the seven exports under `node-red/flows/`. M2 owns ingestion and alert processing. M4 owns SQLite and dashboard rendering.

| From | To | Expected behaviour |
| --- | --- | --- |
| M2 Storage out | M4 Storage in | Pass the entire array to Prepare insert for both modes. |
| M2 Live readings out | M4 Live readings in | Use totalWatts directly for the gauge. Split readings only for the chart. |
| M2 Alerts out and Prolonged alerts out | M4 Alerts in | Display payload.message for active and recovered events. Keep simultaneous alerts visible. |
| M2 Analysis out | M4 Analysis in | Display cost, peakHour, tip and forecast. Show N/A for a null forecast. |
| M2 Analysis status out | M4 Analysis status in | Show Unavailable when available is false. A valid zero bill displays RM 0.00. |
| M4 Configuration out | M2 Configuration in | Send all three numeric settings together using the example below. |
| M2 Configuration status out | M4 Configuration status in | Display accepted, settings and error. Retain effective settings for later browser connections and avoid sending acknowledgements back as edits. |

```json
{"powerThresholdW":2000,"airconDurationMin":240,"lightsDurationMin":180}
```

## Joint checks before the demo

1. Keep only M2's POST /readings handler. Retire the old intake in the same edit and disable Every 2 s on the Test data tab before starting M1's simulator.
2. Use an isolated demo database. Verify 14,755 rows after preload, 14,760 after the first live batch and the same count after a retry. Historical readings should leave live alerts quiet.
3. At 2,430 W expect one household warning. At 1,800 W expect recovery. Check that an invalid threshold edit retains all three previous settings.
4. Stop and restart the analysis service. Live monitoring should continue throughout. Confirm the dashboard recovers on the next successful poll.

The 271 automated tests used isolated flows and a mock analysis API. The shared dashboard, SQLite wiring and real Flask service still need joint testing.

Kee Chun Shang (M2) · 25 December 2026
