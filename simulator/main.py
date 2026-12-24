"""Load past data into Node-RED, then send live readings until stopped.

Examples:
    python main.py
    python main.py --speed 4
    python main.py --print --past-days 0
"""

import argparse
from datetime import datetime

from appliances import MALAYSIA_TIME
from household import default_household
from sender import ConsoleSender, NodeRedSender, ProgressSender
from simulation import Simulation


def positive_number(text):
    number = float(text)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("must be more than 0")
    return number


def zero_or_more(text):
    number = int(text)
    if number < 0:
        raise argparse.ArgumentTypeError("cannot be negative")
    return number


def malaysia_time(text):
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=MALAYSIA_TIME)


def today_at_1730():
    now = datetime.now(MALAYSIA_TIME)
    return now.replace(hour=17, minute=30, second=0, microsecond=0)


def parse_arguments(arguments=None):
    parser = argparse.ArgumentParser(description="Simulate a household's electricity use")
    parser.add_argument("--start", type=malaysia_time, default=today_at_1730(),
                        help="when live mode starts, in Malaysia time, for example "
                             "2026-12-28T17:30 (default: today at 17:30)")
    parser.add_argument("--speed", type=positive_number, default=1,
                        help="simulated minutes per real second (default: 1)")
    parser.add_argument("--past-days", type=zero_or_more, default=30,
                        help="full days of past data to load first (default: 30)")
    parser.add_argument("--seed", type=int, default=0,
                        help="the same seed and start give the same readings (default: 0)")
    parser.add_argument("--url", default=NodeRedSender.DEFAULT_URL,
                        help="where to send readings (default: %(default)s)")
    parser.add_argument("--print", action="store_true", dest="print_only",
                        help="print the readings instead of sending them to Node-RED")
    return parser.parse_args(arguments)


def run_to_console(options):
    simulation = Simulation(default_household(options.seed), ConsoleSender(),
                            options.start, options.past_days)
    simulation.send_past_data()
    simulation.run_live(options.speed)


def run_to_node_red(options):
    node_red = NodeRedSender(options.url)
    simulation = Simulation(default_household(options.seed), ProgressSender(node_red),
                            options.start, options.past_days)
    try:
        simulation.send_past_data()
        print(f"Live from {options.start:%d %b %Y %H:%M}. Press Ctrl+C to stop.")
        simulation.run_live(options.speed)
    finally:
        if node_red.waiting_count:
            print(f"Warning: {node_red.waiting_count} lists of readings were never sent.")
        if node_red.rejected_count:
            print(f"Warning: Node-RED rejected {node_red.rejected_count} lists of readings.")


def main(arguments=None):
    options = parse_arguments(arguments)
    try:
        if options.print_only:
            run_to_console(options)
        else:
            run_to_node_red(options)
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
