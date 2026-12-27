# Simulator (M1)

Simulates a household's electricity use and sends the readings to Node-RED. Object-oriented Python:
one class per appliance. Needs Python 3.8 or later and no extra packages.

Notes and questions for the other members are in [M1_HANDOFF.md](M1_HANDOFF.md).

## Run it

1. Start Node-RED: run `npm start` in the `node-red/` folder. Leave the fake readings ("Every 2 s" in
   the Test data tab) disabled, or their data will mix with this.
2. In a second terminal, from the `simulator/` folder:

```
python main.py
```

To run the whole system, including the analysis service, follow the
[Node-RED README](../node-red/README.md#startup-order--commands).

`main.py` loads 30 full days of past data plus today up to 17:30, then carries on live from 17:30.
One real second is one simulated minute, and readings are sent every 2 seconds. Press Ctrl+C to stop.

It is fine to start Node-RED second, or to restart it. Readings are kept and sent when it is back, as
long as the simulator keeps running.

### Running it again

The database ignores readings it already has. If you run the simulator again with the same start, the
energy total will not change until live mode passes the last saved time. For a fresh demo, stop
the simulator, the analysis service and Node-RED, delete `node-red/readings.db`, then start them again,
Node-RED first.

### Options

| Option | Meaning | Default |
| --- | --- | --- |
| `--start 2026-12-28T17:30` | When live mode starts, in Malaysia time | Today at 17:30 |
| `--speed 4` | Simulated minutes per real second | 1 |
| `--past-days 7` | Full days of past data to load first | 30 |
| `--seed 5` | A different household pattern. The same seed and start give the same readings | 0 |
| `--url http://127.0.0.1:1880/readings` | Where to send readings | This address |
| `--print` | Print the readings instead of sending them. Node-RED is not needed | Off |

## Test it

From the `simulator/` folder:

```
python -m unittest
```

## Files

| File | Contents |
| --- | --- |
| `reading.py` | One reading, in [the shared format](../docs/interfaces.md) |
| `appliances.py` | The `Appliance` base class and the five appliances |
| `household.py` | Holds the appliances and reads them together |
| `sender.py` | Sends readings to the screen or to Node-RED |
| `simulation.py` | Runs the household through simulated time, first past data, then live |
| `main.py` | The command that runs everything |

Power values and usage times are estimates, set in each class in `appliances.py`.
