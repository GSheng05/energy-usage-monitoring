# M1 handoff: appliance simulator

Prepared by M1, 25 December 2026, for M2, M3 and M4. Updated 27 December 2026 to match the
integrated system and add test results.

**Status:** finished and working with the integrated flow on `main`. In a full run on M1's computer on
26 December, all 14,755 past readings were saved, and live readings, alerts and analysis results reached
the dashboard. The automated part of the group's joint check (Phase 10B in the
[M3 handoff](../analysis/handoff.md)) passed on 27 December. Still to do: look over the dashboard, and
rehearse together at normal speed.

- How to run it: [README](README.md)
- Reading format: [interfaces.md](../docs/interfaces.md)

## 1. Everyone, please note

1. **All data is simulated.** Call it "simulated data" in the report and slides. The wattages and usage
   times are estimates.
2. **Keep the fake readings off.** "Every 2 s" in the Test data tab is now disabled. Do not click
   "Sample analysis" or "Sample alert" in a demo either, as they show made-up results.
3. **Start Node-RED first, then the analysis service, then the simulator.** The commands are in the
   [Node-RED README](../node-red/README.md#startup-order--commands). The simulator loads the past data
   in a few seconds, then goes live. Keep it running: readings waiting for Node-RED are lost if the
   simulator is closed.
4. **Reset the database before a fresh demo.** Stop everything, delete `node-red/readings.db` (or move it
   if you want to keep it), then start again in the order above. Without this, running the same dates again
   adds nothing and the total looks stuck.
5. **Use simulated time, never the real clock.** Live mode starts at 17:30 Malaysia time. One real
   second is one simulated minute.
6. **Do not rename the appliances:** `fridge`, `aircon`, `lights`, `washing_machine`, `kettle`.
7. **Use `127.0.0.1`, not `localhost`, in code.** On the Windows PC tested, `localhost` added about 2
   seconds to each request.

### What a demo shows at normal speed

| Real time after going live | Simulated time | What happens |
| --- | --- | --- |
| About 15 to 45 seconds | 17:45 to 18:15 | Lights come on |
| About 2 min 40 s to 3 min 20 s | 20:10 to 20:50 | Kettle, 2,200 W for 3 to 5 simulated minutes. **Household power alert**, then recovery |
| About 3 min 20 s to 3 min 45 s | 20:50 to 21:15 | **Lights alert**, after 3 hours on |
| About 4 to 5 minutes | 21:30 to 22:30 | Aircon comes on at 1,300 W |
| 6 min 30 s | 00:00 | **A new day starts, so "today" totals go back to zero** |
| About 8 to 9 minutes | 01:30 to 02:30 | **Aircon alert**, after 4 hours on |

The alerts use M2's default limits. For a shorter demo, `--speed 2` halves the real times.

The washing machine runs at about 10:00 every third day, so it will not appear in an evening demo.

### Weekends

Saturdays and Sundays differ from weekdays, as M3 asked:

| Appliance | Weekday | Weekend |
| --- | --- | --- |
| Aircon | About 22:00, for 4 to 6 hours | Same, plus about 14:00 for 2 to 3 hours |
| Lights | About 18:00 to 23:00 | About 18:00 to midnight |
| Kettle | About 07:30, 13:00 and 20:30 | About 09:00, 13:00 and 20:30 |

The fridge and washing machine do not change. The weekend afternoon aircon is off again before 17:30, so
the demo table above applies to every day.

## 2. Notes for each member

### M2: Node-RED flows

- Past data is sent to `/readings?mode=historical`, one list per day. Live data is sent to
  `/readings?mode=live`, always five readings with the same timestamp.
- **Alerts use live data only**, as now built. Past data would trigger old alerts.
- After Node-RED has been offline, the missed live lists arrive quickly one after another, still
  labelled live. This could trigger several alerts at once.
- Reply `400` only when the data is wrong. The simulator does not resend after a `400`. It keeps and
  resends after any other error.
- The highest total is about 2,430 W, when the kettle, fridge and lights are on together. A
  whole-house limit above that will never trigger. The default of 2,000 W works: the kettle passes it.
- A kettle use gives only 1 to 3 live readings, so an alert that needs more in a row will miss it.

### M3: analysis

- Add up `energy_kwh`. Do not work out energy from `watts`: past readings are 15 minutes apart, so
  `watts` misses most kettle use.
- The first reading of each appliance has `energy_kwh` of 0, because there is nothing before it.
- The past data has 30 full days, plus today up to 17:30. **Today is not a full day**, so leave it out
  of daily averages and the forecast.
- What to expect with the default settings: about 5 to 7 kWh on a full weekday and 8 to 10 kWh on a full
  weekend day. The peak hour is usually 22:00 or 23:00, and sometimes 14:00 on weekends. The aircon uses
  about two thirds of the energy.
- Today's peak hour can differ from this until the aircon comes on in the evening.

### M4: dashboard and database

- The default past data is 14,755 rows, and live mode adds 5 rows every 2 seconds.
- Keep the `(timestamp, appliance)` primary key. Resending relies on it to avoid double counting.
- The 4,000 W gauge has plenty of room, as the highest total is about 2,430 W.
- "Today" values reset at simulated midnight, 6 min 30 s into live mode. If the demo runs longer, be
  ready to explain it.

## 3. Decisions needed from you

Please write your answer in the table. **If there is no answer by 27 December, the simulator stays as it
is now.** Still open: question 8 for M4, and question 10 for the group.

### M2

| # | Question | Now | What M1 changes if you decide otherwise | Answer |
| --- | --- | --- | --- | --- |
| 1 | Do you confirm the reading format and the two `mode` labels? | As in `interfaces.md` | Field names or request address | Confirmed (M2, 25 Dec 2026). Keep the four fields and five appliance identifiers. Use `POST /readings?mode=live` (exactly five appliances sharing one timestamp) and `POST /readings?mode=historical` (variable-sized batches). Matches M2's implemented ingestion and routing design. |
| 2 | M2 and M4 both have a flow receiving `/readings`. Which one stays? (with M4) | Works with either | Nothing, if the address and labels stay the same | M2 proposes retaining M2's HTTP ingestion and validation flow while M4 retains SQLite storage and dashboard rendering. Only one `POST /readings` handler should remain during integration. Final coordinated replacement requires M4's agreement. **Settled:** M4 agreed on 25 Dec, and `flows.json` now has only M2's handler. |
| 3 | Do you need unusual usage to show alerts, such as an aircon left on all day? | Normal days only | Add an option that creates it | No additional simulator functionality is required. M2 will use configurable thresholds and controlled demonstration scenarios for alert testing. Default household threshold revised to 2,000 W (recovery 1,800 W) to accommodate existing simulated appliance behaviour. |
| 4 | Is one reading every 2 simulated minutes enough for alerts? | 2 minutes | Send more often | Confirmed. One reading per appliance every 2 simulated minutes is sufficient. M2 uses immediate threshold detection with hysteresis and simulated timestamps for duration tracking. |

### M3 (answered in the [M3 handoff](../analysis/handoff.md))

| # | Question | Now | What M1 changes if you decide otherwise | Answer |
| --- | --- | --- | --- | --- |
| 5 | Are 30 full days enough for the forecast? | 30 days | Change the default number of days | Yes, keep 30 days. No change needed. |
| 6 | Should weekends differ from weekdays, to give more interesting results? | Weekends differ | Add weekend usage times | Yes. Done, see Weekends in section 1. |
| 7 | Will the tariff charge more at certain hours? | Flat rate proposed | Usage times, if you want the tips to show a clear saving | No, a flat RM0.50/kWh. No change needed. |

### M4

| # | Question | Now | What M1 changes if you decide otherwise | Answer |
| --- | --- | --- | --- | --- |
| 8 | Is 17:30 a good start for the demo? | 17:30 | Change the default start time | |
| 9 | Is the reset in section 1 (delete `readings.db`) fine? | Done by hand | Nothing, but M1 updates the README if you prefer another way | Yes. M4 agreed to start the demo with a clean `readings.db` ([M2 checklist](../node-red/M2_CONFIRMATIONS.md#8-m4-confirmation-checklist-doris), item 9). |

### Everyone

| # | Question | Now | What M1 changes if you decide otherwise | Answer |
| --- | --- | --- | --- | --- |
| 10 | How long is the live demo? | Normal speed shows the evening in about 5 minutes | Speed or start time | M2: Expects approximately 90–120 seconds for M2's demonstration. Total group demonstration duration remains subject to team agreement. |
| 11 | Are you happy with the appliances and their wattages? | Five appliances, estimated values | Values are easy to change. Adding or renaming an appliance also means changes for M2 and M3 | M2: Accepts the current five appliances and estimated wattages. No changes required. |
| 12 | Will everything run on one computer in the demo? | Yes, at `127.0.0.1` | The address, using the `--url` option | M2: Supports running all services on one computer using `127.0.0.1`. |

## 4. Test results

Run on M1's computer (Windows 11, Python 3.12) on 27 December 2026, in a separate copy of `main` at
`a7fa84a`, with temporary databases:

| Tests | Passed |
| --- | --- |
| Simulator | 42 of 42 |
| Analysis | 132 of 132 |
| Node-RED, including the full-system test below | 308 of 308 |

- **Full-system test (Phase 10B):** `test_shared_flask_integration.py` ran the real simulator, Node-RED,
  SQLite and Flask together in about 3 minutes. It covers the past data, live readings, resent readings,
  midnight, a weekend, and recovery after the analysis service stops. The costs, peak hours and
  forecasts match the table in the [M3 handoff](../analysis/handoff.md#phase-10b---shared-system).
- **One rerun:** the 29 tests in `test_aggregation.py` failed to start while several test groups were
  running at once. They passed when run alone, so run the groups one after another.
- **Not covered:** how the dashboard looks on screen, and a demo at normal speed.

The commands are in the [Node-RED README](../node-red/README.md#test-commands).

## 5. If you change something

Tell M1 before changing any of these, because the simulator depends on them:

- The `/readings` address, port 1880, or the `mode` labels
- Field names, appliance names or the timestamp format
- What the `200` and `400` replies mean
- The database primary key
