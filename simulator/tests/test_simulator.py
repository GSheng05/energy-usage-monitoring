import unittest
from datetime import datetime, timedelta

from appliances import (
    MALAYSIA_TIME, AirConditioner, Appliance, Fridge, Kettle, ScheduledAppliance, Session,
    WashingMachine,
)
from household import Household, default_household


def at(hour, minute=0, day=22):
    return datetime(2026, 12, day, hour, minute, tzinfo=MALAYSIA_TIME)


class FiveMinuteAircon(ScheduledAppliance):
    """The example in docs/interfaces.md: 1,200 W from 20:00 to 20:05."""

    def plan_day(self, day, rng):
        start = datetime(day.year, day.month, day.day, 20, tzinfo=MALAYSIA_TIME)
        return [Session(start, start + timedelta(minutes=5), 1200)]


def total_energy(appliance, start, hours, step):
    readings = [appliance.read(start + timedelta(minutes=m))
                for m in range(0, hours * 60 + 1, step)]
    return sum(r.energy_kwh for r in readings)


class ReadingTests(unittest.TestCase):
    def test_matches_documented_example(self):
        aircon = FiveMinuteAircon("aircon")
        readings = [aircon.read(at(20, m)) for m in (0, 2, 4, 6)]
        self.assertEqual([r.watts for r in readings], [1200, 1200, 1200, 0])
        self.assertEqual([r.energy_kwh for r in readings], [0, 0.04, 0.04, 0.02])

    def test_json_format_uses_utc(self):
        self.assertEqual(FiveMinuteAircon("aircon").read(at(20)).to_dict(), {
            "appliance": "aircon", "timestamp": "2026-12-22T12:00:00Z",
            "watts": 1200, "energy_kwh": 0.0,
        })

    def test_rejects_readings_out_of_order(self):
        fridge = Fridge()
        fridge.read(at(20))
        with self.assertRaises(ValueError):
            fridge.read(at(19))


class ApplianceTests(unittest.TestCase):
    def test_base_class_cannot_be_created(self):
        with self.assertRaises(TypeError):
            Appliance("anything")

    def test_energy_does_not_depend_on_reading_interval(self):
        every_2 = total_energy(Kettle(), at(0), 24, 2)
        every_15 = total_energy(Kettle(), at(0), 24, 15)
        self.assertGreater(every_2, 0)
        self.assertAlmostEqual(every_2, every_15, places=4)

    def test_aircon_keeps_running_past_midnight(self):
        self.assertEqual(AirConditioner().power_at(at(1, day=23)), 700)
        self.assertEqual(AirConditioner().power_at(at(12)), 0)

    def test_washing_machine_runs_every_third_day(self):
        used = [total_energy(WashingMachine(), at(0, day=d), 23, 1) > 0 for d in range(1, 10)]
        self.assertEqual(used[:3].count(True), 1)
        self.assertEqual(used[:3] * 3, used)


class HouseholdTests(unittest.TestCase):
    def test_reads_all_five_agreed_appliances(self):
        names = [r.appliance for r in default_household().read_all(at(20))]
        self.assertEqual(names, ["fridge", "aircon", "lights", "washing_machine", "kettle"])

    def test_same_seed_repeats_and_other_seed_differs(self):
        def day(seed):
            home = default_household(seed)
            return [home.read_all(at(0) + timedelta(minutes=m)) for m in range(0, 1440, 2)]
        self.assertEqual(day(1), day(1))
        self.assertNotEqual(day(1), day(2))

    def test_rejects_duplicate_names(self):
        with self.assertRaises(ValueError):
            Household([Fridge(), Fridge()])


if __name__ == "__main__":
    unittest.main()
