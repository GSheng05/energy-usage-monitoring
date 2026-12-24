"""Tests for deterministic, appliance-specific saving recommendations."""

import unittest
from decimal import Decimal

from analysis.energy import filter_by_date, get_latest_date, validate_readings
from analysis.saving_tips import generate_saving_tip
from analysis.tests.fixtures import make_reading


class SavingTipTests(unittest.TestCase):
    def test_each_dominant_appliance_has_a_specific_tip(self) -> None:
        examples = {
            "fridge": "Check the door seal",
            "aircon": "reducing its operating time",
            "lights": "Switch off unnecessary lighting",
            "washing_machine": "washing full loads",
            "kettle": "Boil only the required amount",
        }
        for appliance, recommendation in examples.items():
            with self.subTest(appliance=appliance):
                readings = validate_readings([
                    make_reading(appliance=appliance, watts=0, energy_kwh=2)
                ])
                tip = generate_saving_tip(readings)
                self.assertIn("100.0%", tip)
                self.assertIn(recommendation, tip)

    def test_percentage_uses_total_energy_across_readings(self) -> None:
        readings = validate_readings([
            make_reading(energy_kwh=5),
            make_reading(timestamp="2026-12-22T12:04:00Z", energy_kwh=1.5),
            make_reading(appliance="lights", energy_kwh=3.5),
        ])
        self.assertIn("65.0%", generate_saving_tip(iter(readings)))

    def test_threshold_is_inclusive_and_ties_are_deterministic(self) -> None:
        readings = validate_readings([
            make_reading(appliance="aircon", energy_kwh=1),
            make_reading(appliance="fridge", energy_kwh=1),
        ])
        tip = generate_saving_tip(readings)
        self.assertIn("refrigerator", tip)
        self.assertIn("50.0%", tip)
        self.assertEqual(generate_saving_tip(reversed(readings)), tip)
        self.assertEqual(generate_saving_tip(readings, Decimal("0.50")), tip)

    def test_no_dominant_appliance(self) -> None:
        readings = validate_readings([
            make_reading(appliance=name, energy_kwh=energy)
            for name, energy in (("aircon", 4), ("fridge", 3), ("lights", 3))
        ])
        self.assertEqual(
            generate_saving_tip(readings),
            "Switch off appliances when they are not needed to save energy.",
        )
        self.assertIn("40.0%", generate_saving_tip(readings, 0.4))

    def test_threshold_can_be_raised(self) -> None:
        readings = validate_readings([
            make_reading(energy_kwh=6),
            make_reading(appliance="lights", energy_kwh=4),
        ])
        self.assertIn("60.0%", generate_saving_tip(readings))
        self.assertNotIn("60.0%", generate_saving_tip(readings, 0.7))

    def test_invalid_threshold_is_rejected_even_when_empty(self) -> None:
        for threshold in (-1, 1.01, float("nan"), True, "0.5"):
            with self.subTest(threshold=threshold):
                with self.assertRaisesRegex(ValueError, "threshold"):
                    generate_saving_tip([], threshold)

    def test_empty_readings(self) -> None:
        self.assertEqual(
            generate_saving_tip([]), "No energy usage data available yet."
        )

    def test_zero_consumption(self) -> None:
        readings = validate_readings([make_reading(energy_kwh=0)])
        self.assertEqual(
            generate_saving_tip(readings),
            "No electricity consumption recorded today.",
        )

    def test_latest_day_filter_excludes_previous_consumption(self) -> None:
        readings = validate_readings([
            make_reading(timestamp="2026-12-22T15:59:00Z", energy_kwh=100),
            make_reading(
                appliance="lights",
                timestamp="2026-12-22T16:00:00Z",
                energy_kwh=1,
            ),
        ])
        latest_date = get_latest_date(readings)
        assert latest_date is not None
        today = filter_by_date(readings, latest_date)
        self.assertIn("lighting", generate_saving_tip(today))


if __name__ == "__main__":
    unittest.main()
