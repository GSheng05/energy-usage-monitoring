"""Tests for configurable flat-rate electricity costs."""

import unittest
from datetime import date
from decimal import Decimal

from analysis.cost import (
    calculate_appliance_costs,
    calculate_cost,
    calculate_daily_cost,
    calculate_daily_costs,
)
from analysis.energy import calculate_energy_by_appliance, validate_readings
from analysis.tests.fixtures import make_reading, mixed_interval_readings


class CostTests(unittest.TestCase):
    def test_demonstration_tariff_examples(self) -> None:
        examples = (
            (0, "0.00"),
            (1, "0.50"),
            (5, "2.50"),
            (7.70, "3.85"),
            (10, "5.00"),
        )
        for energy, expected in examples:
            with self.subTest(energy=energy):
                self.assertEqual(calculate_cost(energy), Decimal(expected))

    def test_tariff_can_be_overridden(self) -> None:
        self.assertEqual(calculate_cost(10, Decimal("0.65")), Decimal("6.50"))

    def test_zero_tariff(self) -> None:
        self.assertEqual(calculate_cost(10, 0), Decimal("0.00"))

    def test_negative_zero_is_displayed_as_zero(self) -> None:
        self.assertEqual(str(calculate_cost(-0.0)), "0.00")
        self.assertEqual(str(calculate_cost(1, -0.0)), "0.00")

    def test_unrepresentable_cost_has_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "nearest sen"):
            calculate_cost(Decimal("1e30"))

    def test_rounds_half_up_to_nearest_sen(self) -> None:
        self.assertEqual(
            calculate_cost(Decimal("0.01"), Decimal("0.5")), Decimal("0.01")
        )
        self.assertEqual(
            calculate_cost(Decimal("0.009"), Decimal("0.5")), Decimal("0.00")
        )

    def test_invalid_energy_is_rejected(self) -> None:
        for energy in (-1, float("nan"), float("inf"), "1", True):
            with self.subTest(energy=energy):
                with self.assertRaisesRegex(ValueError, "energy_kwh"):
                    calculate_cost(energy)

    def test_invalid_tariff_is_rejected(self) -> None:
        for tariff in (-1, float("nan"), float("inf"), None, True):
            with self.subTest(tariff=tariff):
                with self.assertRaisesRegex(ValueError, "tariff"):
                    calculate_cost(1, tariff)


class GroupedCostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.readings = validate_readings(mixed_interval_readings())

    def test_daily_cost_uses_malaysia_date(self) -> None:
        self.assertEqual(
            calculate_daily_cost(self.readings, date(2026, 12, 22)),
            Decimal("0.16"),
        )
        self.assertEqual(
            calculate_daily_cost(self.readings, date(2026, 12, 23)),
            Decimal("0.18"),
        )

    def test_daily_cost_rounds_after_aggregation(self) -> None:
        # Two half-sen readings cost one sen together, two if rounded early.
        readings = validate_readings(
            make_reading(appliance=name, energy_kwh=0.01)
            for name in ("lights", "fridge")
        )
        self.assertEqual(
            calculate_daily_cost(readings, date(2026, 12, 22), 0.50),
            Decimal("0.01"),
        )

    def test_daily_costs(self) -> None:
        self.assertEqual(
            calculate_daily_costs(self.readings),
            {
                date(2026, 12, 22): Decimal("0.16"),
                date(2026, 12, 23): Decimal("0.18"),
            },
        )

    def test_costs_per_appliance(self) -> None:
        energy = calculate_energy_by_appliance(self.readings)
        before = energy.copy()
        self.assertEqual(
            calculate_appliance_costs(energy),
            {
                "aircon": Decimal("0.33"),
                "fridge": Decimal("0.00"),
                "lights": Decimal("0.01"),
            },
        )
        self.assertEqual(energy, before)

    def test_custom_tariff_applies_to_both_groupings(self) -> None:
        rate = Decimal("0.65")
        energy = calculate_energy_by_appliance(self.readings)
        costs = calculate_appliance_costs(energy, rate)
        self.assertEqual(costs["aircon"], Decimal("0.43"))
        daily = calculate_daily_costs(iter(self.readings), rate)
        self.assertEqual(daily[date(2026, 12, 23)], Decimal("0.24"))

    def test_invalid_appliance_energy_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "aircon.*energy_kwh"):
            calculate_appliance_costs({"aircon": -1})

    def test_empty_data(self) -> None:
        self.assertEqual(
            calculate_daily_cost([], date(2026, 12, 23)), Decimal("0.00")
        )
        self.assertEqual(calculate_appliance_costs({}), {})
        self.assertEqual(calculate_daily_costs([]), {})

    def test_tariff_is_validated_even_for_empty_data(self) -> None:
        with self.assertRaisesRegex(ValueError, "tariff"):
            calculate_appliance_costs({}, -1)
        with self.assertRaisesRegex(ValueError, "tariff"):
            calculate_daily_costs([], -1)


if __name__ == "__main__":
    unittest.main()
