"""Test the combined analysis result and its dashboard contract."""

import json
import unittest
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from analysis.config import MALAYSIA_TIME
from analysis.energy import validate_readings
from analysis.pipeline import analyze_readings
from analysis.tests.fixtures import (
    make_day_readings,
    make_history,
    make_reading,
)


class PipelineTests(unittest.TestCase):
    def test_matches_documented_dashboard_response(self) -> None:
        history = make_history(date(2026, 12, 22), 7)
        today = [
            make_reading(timestamp="2026-12-22T14:00:00Z", energy_kwh=5),
            make_reading(
                appliance="lights",
                timestamp="2026-12-22T12:00:00Z",
                energy_kwh=2.7,
            ),
        ]
        result = analyze_readings(history + today)
        self.assertEqual(
            result,
            {
                "cost": 3.85,
                "peakHour": "22:00",
                "tip": (
                    "Your air conditioner accounts for 64.9% of today's "
                    "energy usage. Consider reducing its operating time."
                ),
                "forecast": 120.0,
            },
        )
        self.assertIs(type(result["cost"]), float)
        self.assertIs(type(result["forecast"]), float)
        self.assertEqual(
            json.loads(json.dumps(result, allow_nan=False)), result
        )

    def test_empty_data(self) -> None:
        result = analyze_readings([])
        self.assertEqual(
            result,
            {
                "cost": 0.0,
                "peakHour": "N/A",
                "tip": "No energy usage data available yet.",
                "forecast": None,
            },
        )
        self.assertEqual(
            json.loads(json.dumps(result, allow_nan=False)), result
        )

    def test_nonempty_day_with_insufficient_history(self) -> None:
        result = analyze_readings([make_reading(watts=0, energy_kwh=1.5)])
        self.assertEqual(result["cost"], 0.75)
        self.assertEqual(result["peakHour"], "20:00")
        self.assertIn("air conditioner", result["tip"])
        self.assertIsNone(result["forecast"])

    def test_zero_bill_and_zero_forecast_are_valid_numbers(self) -> None:
        readings = make_history(date(2026, 12, 23), 8, daily_energy_kwh=0)
        result = analyze_readings(readings)
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["forecast"], 0.0)
        self.assertEqual(result["peakHour"], "N/A")
        self.assertEqual(
            result["tip"], "No electricity consumption recorded today."
        )
        self.assertIs(type(result["forecast"]), float)

    def test_uses_latest_myt_day_and_earliest_tied_peak(self) -> None:
        result = analyze_readings([
            make_reading(timestamp="2026-12-23T17:00:00Z", energy_kwh=1),
            make_reading(timestamp="2026-12-22T15:59:00Z", energy_kwh=100),
            make_reading(
                appliance="lights",
                timestamp="2026-12-23T16:00:00Z",
                energy_kwh=1,
            ),
        ])
        self.assertEqual(result["cost"], 1.0)
        self.assertEqual(result["peakHour"], "00:00")
        self.assertIn("50.0%", result["tip"])

    def test_validates_once_and_accepts_a_generator(self) -> None:
        readings = [make_reading(energy_kwh=2)]
        before = deepcopy(readings)
        with patch(
            "analysis.pipeline.validate_readings", wraps=validate_readings
        ) as validator:
            result = analyze_readings(iter(readings))
        validator.assert_called_once()
        self.assertEqual(result["cost"], 1.0)
        self.assertEqual(readings, before)

    def test_duplicates_and_invalid_readings_raise_errors(self) -> None:
        reading = make_reading()
        with self.assertRaisesRegex(ValueError, "duplicate reading"):
            analyze_readings([reading, reading])
        with self.assertRaisesRegex(
            ValueError, "reading at index 0:.*energy_kwh"
        ):
            analyze_readings([make_reading(energy_kwh=-1)])
        with self.assertRaisesRegex(ValueError, "missing reading fields"):
            analyze_readings([{"appliance": "lights"}])

    def test_invalid_settings_raise_even_without_readings(self) -> None:
        with self.assertRaisesRegex(ValueError, "tariff"):
            analyze_readings([], tariff=-1)
        with self.assertRaisesRegex(ValueError, "live_start"):
            analyze_readings([], live_start=datetime(2026, 12, 22, 0, 4))

    def test_forwards_the_known_live_start(self) -> None:
        transition_day = date(2026, 12, 22)
        start = datetime(2026, 12, 22, 0, 4, tzinfo=MALAYSIA_TIME)
        history = make_history(transition_day, 6, 6, weekend_kwh=9)
        transition = make_day_readings(transition_day, transition_minutes=4)
        today = make_reading(timestamp="2026-12-22T16:00:00Z")
        readings = history + transition + [today]
        self.assertIsNone(analyze_readings(readings)["forecast"])
        self.assertEqual(
            analyze_readings(readings, live_start=start)["forecast"], 107.14
        )


class WeekendPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        # 26 December 2026 is a Saturday.
        self.saturday = date(2026, 12, 26)
        self.history = make_history(self.saturday, 7, 6, weekend_kwh=9)
        self.weekend_today = [
            make_reading(timestamp="2026-12-26T06:00:00Z", energy_kwh=3),
            make_reading(
                appliance="lights",
                timestamp="2026-12-26T09:00:00Z",
                energy_kwh=1,
            ),
        ]

    def test_forecast_includes_weekdays_and_weekends_equally(self) -> None:
        result = analyze_readings(self.history + self.weekend_today)
        self.assertEqual(result["cost"], 2.0)
        self.assertEqual(result["forecast"], 102.86)
        self.assertEqual(result["peakHour"], "14:00")
        self.assertIn("air conditioner accounts for 75.0%", result["tip"])

    def test_incomplete_weekend_day_is_excluded(self) -> None:
        # The first historical day is Saturday; remove its off fridge row.
        incomplete = self.history[1:] + self.weekend_today
        result = analyze_readings(incomplete)
        self.assertIsNone(result["forecast"])
        self.assertEqual(result["cost"], 2.0)

    def test_weekday_peak_and_tip_follow_actual_consumption(self) -> None:
        monday = date(2026, 12, 28)
        history = make_history(monday, 7, 6, weekend_kwh=9)
        today = [
            make_reading(timestamp="2026-12-28T06:00:00Z", energy_kwh=1),
            make_reading(
                appliance="lights",
                timestamp="2026-12-28T13:00:00Z",
                energy_kwh=3,
            ),
        ]
        result = analyze_readings(history + today)
        self.assertEqual(result["peakHour"], "21:00")
        self.assertIn("lighting accounts for 75.0%", result["tip"])
        self.assertEqual(result["forecast"], 102.86)

    def test_current_day_changes_do_not_affect_forecast(self) -> None:
        before = analyze_readings(self.history + self.weekend_today)
        after = analyze_readings(
            self.history + self.weekend_today + [
                make_reading(
                    appliance="kettle",
                    timestamp="2026-12-26T12:00:00Z",
                    energy_kwh=5,
                )
            ]
        )
        self.assertGreater(after["cost"], before["cost"])
        self.assertEqual(after["peakHour"], "20:00")
        self.assertIn("kettle", after["tip"])
        self.assertEqual(after["forecast"], before["forecast"])

    def test_one_tariff_override_applies_to_both_costs(self) -> None:
        readings = self.history + self.weekend_today
        before = analyze_readings(readings)
        after = analyze_readings(readings, tariff=Decimal("0.75"))
        self.assertEqual(after["cost"], 3.0)
        self.assertEqual(after["forecast"], 154.29)
        self.assertEqual(after["peakHour"], before["peakHour"])
        self.assertEqual(after["tip"], before["tip"])


if __name__ == "__main__":
    unittest.main()
