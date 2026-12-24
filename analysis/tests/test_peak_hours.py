"""Tests for peak-hour selection from the target simulated day."""

import unittest

from analysis.energy import filter_by_date, get_latest_date, validate_readings
from analysis.peak_hours import identify_peak_hour
from analysis.tests.fixtures import make_reading


class PeakHourTests(unittest.TestCase):
    def test_hour_combines_appliances_and_intervals(self) -> None:
        readings = validate_readings([
            make_reading(timestamp="2026-12-22T12:00:00Z", energy_kwh=0.4),
            make_reading(
                appliance="fridge",
                timestamp="2026-12-22T12:00:00Z",
                energy_kwh=0.3,
            ),
            make_reading(
                timestamp="2026-12-22T12:02:00Z", watts=0, energy_kwh=0.2
            ),
            make_reading(timestamp="2026-12-22T13:00:00Z", energy_kwh=0.8),
        ])
        self.assertEqual(identify_peak_hour(readings), "20:00")

    def test_ties_select_earliest_hour_regardless_of_input_order(self) -> None:
        readings = validate_readings([
            make_reading(timestamp="2026-12-22T14:00:00Z", energy_kwh=1),
            make_reading(timestamp="2026-12-22T12:00:00Z", energy_kwh=1),
        ])
        self.assertEqual(identify_peak_hour(readings), "20:00")
        self.assertEqual(identify_peak_hour(reversed(readings)), "20:00")

    def test_latest_day_filter_excludes_previous_day_peak(self) -> None:
        readings = validate_readings([
            make_reading(timestamp="2026-12-22T15:59:00Z", energy_kwh=10),
            make_reading(timestamp="2026-12-22T16:00:00Z", energy_kwh=0.4),
            make_reading(timestamp="2026-12-22T17:00:00Z", energy_kwh=0.3),
        ])
        latest_date = get_latest_date(readings)
        assert latest_date is not None
        today = filter_by_date(readings, latest_date)
        self.assertEqual(identify_peak_hour(today), "00:00")

    def test_empty_readings(self) -> None:
        self.assertEqual(identify_peak_hour([]), "N/A")

    def test_zero_energy_has_no_peak_with_positive_watts(self) -> None:
        readings = validate_readings([make_reading(energy_kwh=0)])
        self.assertEqual(identify_peak_hour(readings), "N/A")


if __name__ == "__main__":
    unittest.main()
