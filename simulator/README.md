# Simulator (M1)

Object-oriented Python: one class per appliance. Needs Python 3 and no extra packages.

Run these from the `simulator/` folder:

```
python main.py --start 2026-12-22T19:00 --hours 4
python -m unittest
```

| File | Contents |
| --- | --- |
| `reading.py` | One reading, in [the shared format](../docs/interfaces.md) |
| `appliances.py` | The `Appliance` base class and the five appliances |
| `household.py` | Holds the appliances and reads them together |
| `sender.py` | Sends readings to the screen or to Node-RED |
| `simulation.py` | Runs the household through simulated time, starting with past data |
| `main.py` | Prints readings to the screen |

Power values and usage times are estimates, set at the top of each class.

Not built yet: live mode, and running everything from `main.py`.
