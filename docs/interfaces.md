# Interfaces

Status: **draft**. HTTP is the chosen transport; the group still needs to agree the details below.

## Reading: simulator to Node-RED

`POST http://localhost:1880/readings` with `Content-Type: application/json`

```json
{
  "appliance": "fridge",
  "timestamp": "2026-12-22T08:30:00Z",
  "watts": 142.5
}
```

| Field | Type | Notes |
| --- | --- | --- |
| `appliance` | string | Appliance name |
| `timestamp` | string | ISO 8601, in UTC |
| `watts` | number | Power at that moment, 0 or more |

## Still to agree

- [ ] Endpoint path and response codes
- [ ] How often the simulator sends readings
- [ ] SQLite schema (`database/`)
- [ ] How Node-RED calls the analysis module, and the format of its results
- [ ] Alert thresholds and the electricity tariff
