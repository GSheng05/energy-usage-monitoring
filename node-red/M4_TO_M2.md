# M4 to M2 — Dashboard side ready

Hi Chun Shang, the dashboard side of `flows.json` is ready for your M2 flows. Once this pull request is merged, `flows.json` is yours to edit. Please tell me when you are done, so we don't both edit it.

This follows your [handoff note](M2_TO_M4.md) and my replies in the [ten-item checklist](M2_CONFIRMATIONS.md#8-m4-confirmation-checklist-doris).

## What I added

All of these are in the `Energy readings` tab.

| Part | What it does |
| --- | --- |
| Storage | Saves the readings array through `Prepare insert`. |
| Live readings | Sends `totalWatts` to the gauge and each reading to the chart. |
| Alerts | Shows household, aircon and lights messages in separate boxes, using `rule` and `message`. |
| Analysis | Shows cost, peak hour, tip and the 30-day forecast. A null forecast shows N/A. |
| Analysis status | Shows Unavailable when `available` is false. |
| Alert settings | Sends all three limits together, and shows the settings in use and any error. |

## What I need from you

**1. Import your seven M2 tabs and connect these links**

| From (M2) | To (M4) |
| --- | --- |
| `Storage out` | `M4 Storage in` |
| `Live readings out` | `M4 Live readings in` |
| `Alerts out` | `Alerts in` |
| `Prolonged alerts out` | `Alerts in` |
| `Analysis out` | `Analysis in` |
| `Analysis status out` | `M4 Analysis status in` |
| `Configuration status out` | `M4 Configuration status in` |

| From (M4) | To (M2) |
| --- | --- |
| `M4 Configuration out` | `Configuration in` |

**2. Remove my old intake in the same edit**

- `[post] /readings`, `Check reading` and its HTTP response node
- `Total watts`, `One line per appliance` and the `Readings` debug node

Please keep `Prepare insert`, `Total now` and `Watts chart`.

**3. Leave the test data off**

`Every 2 s` in the `Test data` tab is disabled. Please keep it that way, because it sends only three appliances. `Sample analysis` and `Sample alert` only run when clicked.

## Until your flows are connected

The gauge and chart stay still, and **Save** in Alert settings does nothing. This is expected.

## Checks to do together

1. Start with a new `readings.db`, then run Jason's simulator.
2. Check that the gauge, chart, energy used and alerts update.
3. Save new alert limits, then try a negative number. The previous limits should stay.
4. Stop and restart M3's analysis service. The dashboard should show Unavailable, then recover.

Doris (M4) · 25 December 2026
