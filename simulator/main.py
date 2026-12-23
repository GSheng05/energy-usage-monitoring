"""Print simulated readings. Example: python main.py --start 2026-12-22T19:00 --hours 4"""

import argparse
import json
from datetime import datetime, timedelta

from appliances import MALAYSIA_TIME
from household import default_household


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main():
    parser = argparse.ArgumentParser(description="Simulate household appliance readings")
    parser.add_argument("--start", type=datetime.fromisoformat, default="2026-12-22T19:00",
                        help="start in Malaysia time, for example 2026-12-22T19:00")
    parser.add_argument("--hours", type=positive, default=1, help="simulated hours to run")
    parser.add_argument("--step", type=positive, default=2,
                        help="simulated minutes between readings")
    parser.add_argument("--seed", type=int, default=0, help="same seed, same readings")
    args = parser.parse_args()

    household = default_household(args.seed)
    now = args.start.replace(tzinfo=MALAYSIA_TIME)
    end = now + timedelta(hours=args.hours)
    while now <= end:
        for reading in household.read_all(now):
            print(json.dumps(reading.to_dict()))
        now += timedelta(minutes=args.step)


if __name__ == "__main__":
    main()
