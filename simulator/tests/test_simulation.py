import unittest
from datetime import datetime, timedelta

from appliances import MALAYSIA_TIME
from household import default_household
from sender import Sender
from simulation import Simulation

LIVE_START = datetime(2026, 12, 24, 17, 30, tzinfo=MALAYSIA_TIME)
PAST_START = datetime(2026, 11, 24, 0, 0, tzinfo=MALAYSIA_TIME)


class RecordingSender(Sender):
    """Keeps every list it is given, so tests can look at them."""

    def __init__(self):
        self.lists = []

    def send(self, readings):
        self.lists.append(list(readings))
        return True

    def all_readings(self):
        return [reading for readings in self.lists for reading in readings]


def run_past_data(live_start=LIVE_START, **options):
    sender = RecordingSender()
    Simulation(default_household(), sender, live_start, **options).send_past_data()
    return sender


class PastDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.past = run_past_data()  # 30 days takes a moment, so the tests share one run

    def test_covers_30_full_days_and_today_until_live_start(self):
        readings = self.past.all_readings()
        self.assertEqual(readings[0].timestamp, PAST_START)
        self.assertEqual(readings[-1].timestamp, LIVE_START)
        # 30 days of 96 times, plus 00:00 to 17:30 today, for 5 appliances
        self.assertEqual(len(readings), (30 * 96 + 71) * 5)

    def test_no_duplicates_and_even_steps(self):
        readings = self.past.all_readings()
        self.assertEqual(len({(r.appliance, r.timestamp) for r in readings}), len(readings))
        times = sorted({r.timestamp for r in readings})
        gaps = {later - earlier for earlier, later in zip(times, times[1:])}
        self.assertEqual(gaps, {timedelta(minutes=15)})

    def test_sends_one_list_per_day(self):
        lists = self.past.lists
        self.assertEqual(len(lists), 31)
        for readings in lists:
            self.assertEqual(len({r.timestamp.date() for r in readings}), 1)

    def test_no_energy_is_lost_between_readings(self):
        sent = {}
        for r in self.past.all_readings():
            sent[r.appliance] = sent.get(r.appliance, 0) + r.energy_kwh
        household = default_household()
        household.read_all(PAST_START)
        for expected in household.read_all(LIVE_START):
            self.assertAlmostEqual(sent[expected.appliance], expected.energy_kwh, places=2)

    def test_ends_exactly_at_an_uneven_live_start(self):
        live_start = LIVE_START.replace(minute=37)
        times = sorted({r.timestamp for r in run_past_data(live_start, past_days=1).all_readings()})
        self.assertEqual(times[-1], live_start)
        self.assertEqual(times[-1] - times[-2], timedelta(minutes=7))

    def test_can_skip_past_days(self):
        readings = run_past_data(past_days=0).all_readings()
        self.assertEqual(readings[0].timestamp, LIVE_START.replace(hour=0, minute=0))

    def test_rejects_a_start_without_a_time_zone(self):
        with self.assertRaises(ValueError):
            run_past_data(datetime(2026, 12, 24, 17, 30))


if __name__ == "__main__":
    unittest.main()
