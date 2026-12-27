# Interfaces

Status: **agreed and in use.** Proposed by M1 on 23 Dec 2026, settled by 25 Dec and integrated in
`node-red/flows.json` on 26 Dec. The replies are in [M3's](../analysis/M3_CONFIRMATIONS.md) and
[M2's](../node-red/M2_CONFIRMATIONS.md) checklists.

## Reading: simulator to Node-RED

| Data | Request | Body |
| --- | --- | --- |
| Live | `POST http://127.0.0.1:1880/readings?mode=live` | A list of exactly five readings, one per appliance, all with the same timestamp |
| Past | `POST http://127.0.0.1:1880/readings?mode=historical` | A list of any length |

Send `Content-Type: application/json`. Use `127.0.0.1` in code, because `localhost` can add about 2
seconds to every request on Windows. Each reading looks like this:

```json
{
  "appliance": "aircon",
  "timestamp": "2026-12-22T12:02:00Z",
  "watts": 1200,
  "energy_kwh": 0.04
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `appliance` | string | `fridge`, `aircon`, `lights`, `washing_machine` or `kettle` |
| `timestamp` | string | When the reading was taken, in simulated time. ISO 8601, UTC |
| `watts` | number | Power at that moment. 0 when the appliance is off |
| `energy_kwh` | number | Energy used since this appliance's previous reading. Not a running total |

Node-RED replies `200` if accepted. If any reading is invalid, it replies `400` and saves none of the
list.

### Timestamp

- It is the time of the reading, not the time the appliance was turned on. Every appliance keeps
  sending readings while it is off.
- To find when an appliance was turned on, look for `watts` going from 0 to above 0.
- Convert to Malaysia time (UTC+8) before working out peak hours, days or bills.

### Energy

kWh = watts / 1000 x hours. Add up `energy_kwh` to get the usage for any period. Do not work it out
from `watts`, because an appliance can switch on or off between two readings.

Example: a 1,200 W aircon is on from 20:00 to 20:05, Malaysia time.

| Time | `watts` | `energy_kwh` | Meaning |
| --- | --- | --- | --- |
| 20:00 | 1200 | 0 | Just turned on |
| 20:02 | 1200 | 0.04 | On for 2 minutes |
| 20:04 | 1200 | 0.04 | On for 2 more minutes |
| 20:06 | 0 | 0.02 | On for 1 of these 2 minutes |
| Total | | 0.10 | 1.2 kW x 5 minutes |

## Timing

| Mode | Behaviour |
| --- | --- |
| Live | 1 real second = 1 simulated minute. Each appliance sends every 2 real seconds, which is every 2 simulated minutes |
| Past data | 30 full days plus the current day up to 17:30, one reading per appliance every 15 simulated minutes. Sent once before live mode, one list per day |

The speed is a setting in the simulator. The default past data is 14,755 readings.
Live mode starts at 17:30 simulated time, so that a short demo shows the evening.

## Storage

One `readings` table with the four fields above, and no duplicate `appliance` + `timestamp`.
M4 owns the schema in [database/schema.sql](../database/schema.sql). The database is
`node-red/readings.db`. Only Node-RED writes to it, and the analysis service only reads it.

## Analysis: Node-RED to Python

Node-RED calls `GET http://127.0.0.1:5000/analysis` every 10 real seconds, with a 5-second timeout. The
analysis service is functional Python with Flask. It replies `200` with these fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `cost` | number | Cost so far for the current simulated day, in RM |
| `peakHour` | string | Hour with the most energy that day, such as `"22:00"`, or `"N/A"` |
| `tip` | string | One saving tip |
| `forecast` | number or null | Estimated cost of the next 30 days, in RM. Null if there are fewer than 7 complete past days |

- The tariff is a flat RM0.50/kWh, a demo rate set in `analysis/config.py`.
- Days and hours are in Malaysia time. The current day is the day of the latest reading.
- `503` means the database is unavailable and `500` means an unexpected error. The dashboard then shows
  "Unavailable", and Node-RED tries again at the next call.

Full details are in the [M3 handoff](../analysis/handoff.md).

## Alerts

These use live readings and simulated time only. The limits can be changed on the dashboard.

| Alert | Default limit |
| --- | --- |
| Household power | Above 2,000 W. Recovers at 1,800 W or below |
| Aircon left on | 240 minutes without a break |
| Lights left on | 180 minutes without a break |

Full details are in the [Node-RED README](../node-red/README.md).
