import unittest
from datetime import datetime, timedelta
from unittest import mock

from appliances import MALAYSIA_TIME
from household import default_household
from sender import HISTORICAL, LIVE, Sender
from simulation import Simulation

LIVE_START = datetime(2026, 12, 24, 17, 30, tzinfo=MALAYSIA_TIME)
PAST_START = datetime(2026, 11, 24, 0, 0, tzinfo=MALAYSIA_TIME)


class RecordingSender(Sender):
    """Keeps every list it is given, so tests can look at them."""

    def __init__(self):
        self.lists = []
        self.modes = []

    def send(self, readings, mode):
        self.lists.append(list(readings))
        self.modes.append(mode)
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
        self.assertEqual(set(self.past.modes), {HISTORICAL})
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



class FakeTime:
    """Replaces the time module, so live tests finish at once."""

    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class SlowSender(RecordingSender):
    """Takes some fake time for each send, and notes when each send started."""

    def __init__(self, fake_time, seconds_per_send):
        super().__init__()
        self._time = fake_time
        self._seconds_per_send = seconds_per_send
        self.sent_at = []

    def send(self, readings, mode):
        self.sent_at.append(self._time.now)
        self._time.sleep(self._seconds_per_send(len(self.sent_at)))
        return super().send(readings, mode)


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.time = FakeTime()
        patcher = mock.patch("simulation.time", self.time)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_live(self, seconds_per_send=lambda count: 0, **options):
        sender = SlowSender(self.time, seconds_per_send)
        Simulation(default_household(), sender, LIVE_START).run_live(**options)
        return sender

    def test_sends_all_five_appliances_at_the_same_time(self):
        sender = self.run_live(max_steps=3)
        self.assertEqual([len(readings) for readings in sender.lists], [5, 5, 5])
        self.assertEqual(sender.modes, [LIVE] * 3)
        self.assertEqual([{r.timestamp for r in readings} for readings in sender.lists],
                         [{LIVE_START + timedelta(minutes=m)} for m in (2, 4, 6)])

    def test_sends_every_two_seconds(self):
        self.assertEqual(self.run_live(max_steps=3).sent_at, [102, 104, 106])

    def test_speed_can_be_changed(self):
        self.assertEqual(self.run_live(max_steps=3, minutes_per_second=4).sent_at,
                         [100.5, 101, 101.5])

    def test_slow_sends_do_not_cause_drift(self):
        sender = self.run_live(lambda count: 0.7, max_steps=100)
        self.assertAlmostEqual(sender.sent_at[-1], 100 + 100 * 2)

    def test_catches_up_after_a_long_delay(self):
        sender = self.run_live(lambda count: 5 if count == 1 else 0, max_steps=5)
        self.assertEqual(sender.sent_at, [102, 107, 107, 108, 110])

    def test_no_gap_or_double_counting_after_past_data(self):
        sender = RecordingSender()
        simulation = Simulation(default_household(), sender, LIVE_START, past_days=1)
        simulation.send_past_data()
        simulation.run_live(max_steps=300)
        readings = sender.all_readings()
        self.assertEqual(len({(r.appliance, r.timestamp) for r in readings}), len(readings))

        sent = {}
        for r in readings:
            sent[r.appliance] = sent.get(r.appliance, 0) + r.energy_kwh
        household = default_household()
        household.read_all(readings[0].timestamp)
        for expected in household.read_all(LIVE_START + timedelta(minutes=600)):
            self.assertAlmostEqual(sent[expected.appliance], expected.energy_kwh, places=3)

    def test_rejects_a_speed_of_zero(self):
        with self.assertRaises(ValueError):
            self.run_live(minutes_per_second=0, max_steps=1)


if __name__ == "__main__":
    unittest.main()
