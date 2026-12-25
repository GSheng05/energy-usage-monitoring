"""Tests for input validation, time conversion and energy aggregation."""

import unittest
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal

from analysis.config import APPLIANCES, MALAYSIA_TIME
from analysis.energy import (
    calculate_daily_energy,
    calculate_energy_by_appliance,
    calculate_hourly_energy,
    calculate_total_energy,
    filter_by_date,
    get_latest_date,
    to_malaysia_time,
    validate_reading,
    validate_readings,
)
from analysis.tests.fixtures import (
    aircon_example,
    make_reading,
    mixed_interval_readings,
)


class ReadingValidationTests(unittest.TestCase):
    def test_valid_reading_is_normalised(self) -> None:
        reading = validate_reading(make_reading())
        self.assertEqual(reading.appliance, "aircon")
        self.assertEqual(
            reading.timestamp,
            datetime(2026, 12, 22, 20, 2, tzinfo=MALAYSIA_TIME),
        )
        self.assertEqual(reading.watts, Decimal("1200"))
        self.assertEqual(reading.energy_kwh, Decimal("0.04"))

    def test_all_confirmed_appliances_are_accepted(self) -> None:
        for appliance in APPLIANCES:
            with self.subTest(appliance=appliance):
                reading = validate_reading(make_reading(appliance=appliance))
                self.assertEqual(reading.appliance, appliance)

    def test_missing_fields_are_rejected(self) -> None:
        for field in make_reading():
            with self.subTest(field=field):
                incomplete = dict(make_reading())
                incomplete.pop(field)
                with self.assertRaisesRegex(ValueError, field):
                    validate_reading(incomplete)

    def test_unknown_appliances_are_rejected(self) -> None:
        for appliance in ("", "fan", None, 123):
            with self.subTest(appliance=appliance):
                reading = dict(make_reading(), appliance=appliance)
                with self.assertRaisesRegex(ValueError, "unknown appliance"):
                    validate_reading(reading)

    def test_invalid_power_and_energy_are_rejected(self) -> None:
        invalid_values = (
            -1, float("nan"), float("inf"), float("-inf"), "0.4", True, None
        )
        for field in ("watts", "energy_kwh"):
            for value in invalid_values:
                with self.subTest(field=field, value=value):
                    reading = dict(make_reading())
                    reading[field] = value
                    with self.assertRaisesRegex(ValueError, field):
                        validate_reading(reading)

    def test_non_mapping_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "mapping"):
            validate_reading(None)

    def test_duplicate_readings_are_rejected(self) -> None:
        equivalent_utc = make_reading(timestamp="2026-12-22T12:02:00+00:00")
        with self.assertRaisesRegex(ValueError, "duplicate reading"):
            validate_readings([make_reading(), equivalent_utc])

    def test_same_timestamp_for_different_appliances_is_valid(self) -> None:
        readings = validate_readings([
            make_reading(), make_reading(appliance="fridge")
        ])
        self.assertEqual(len(readings), 2)

    def test_validation_error_identifies_reading_index(self) -> None:
        for appliance in ("aircon", "fridge"):
            with self.subTest(appliance=appliance):
                invalid = make_reading(appliance=appliance, energy_kwh=-1)
                with self.assertRaisesRegex(
                    ValueError, "index 1: .*energy_kwh"
                ):
                    validate_readings([make_reading(), invalid])

    def test_input_is_unchanged_and_result_immutable(self) -> None:
        raw = aircon_example()
        before = deepcopy(raw)
        result = validate_readings(raw)
        self.assertEqual(raw, before)
        self.assertEqual(result, validate_readings(raw))
        self.assertIsInstance(result, tuple)
        with self.assertRaises(AttributeError):
            result[0].watts = Decimal("0")


class TimestampTests(unittest.TestCase):
    def test_utc_midnight_boundary(self) -> None:
        self.assertEqual(
            to_malaysia_time("2026-12-22T16:00:00Z"),
            datetime(2026, 12, 23, 0, 0, tzinfo=MALAYSIA_TIME),
        )

    def test_explicit_utc_offset(self) -> None:
        local = to_malaysia_time("2026-12-22T12:02:00+00:00")
        self.assertEqual(local.hour, 20)
        self.assertEqual(local.utcoffset(), timedelta(hours=8))

    def test_fractional_seconds_preserve_distinct_readings(self) -> None:
        readings = validate_readings(
            make_reading(timestamp=f"2026-12-22T12:02:00.{fraction}Z")
            for fraction in ("1", "100001")
        )
        self.assertEqual(
            [r.timestamp.microsecond for r in readings], [100000, 100001]
        )

    def test_invalid_timestamps_are_rejected(self) -> None:
        invalid_timestamps = (
            "not a timestamp",
            "2026-12-22",
            "2026-12-22T12:02:00",
            "2026-12-22T12:02:00+08:00",
            "2026-12-22T12:02:00.1234567Z",
            "2026-12-22T12:02:00+00:00:00.5",
            "2026-02-30T12:02:00Z",
            "9999-12-31T23:59:59Z",
            [],
            {},
            None,
        )
        for timestamp in invalid_timestamps:
            with self.subTest(timestamp=timestamp):
                reading = dict(make_reading(), timestamp=timestamp)
                with self.assertRaisesRegex(ValueError, "timestamp"):
                    validate_reading(reading)


class EnergyAggregationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.readings = validate_readings(mixed_interval_readings())

    def test_documented_aircon_example(self) -> None:
        readings = validate_readings(aircon_example())
        self.assertEqual(calculate_total_energy(readings), Decimal("0.10"))

    def test_zero_watts_does_not_remove_positive_energy(self) -> None:
        readings = validate_readings([
            make_reading(watts=0, energy_kwh=0.02),
        ])
        self.assertEqual(calculate_total_energy(readings), Decimal("0.02"))

    def test_mixed_reading_intervals(self) -> None:
        self.assertEqual(
            calculate_total_energy(self.readings), Decimal("0.685")
        )

    def test_latest_date_uses_maximum_simulated_timestamp(self) -> None:
        latest = get_latest_date(reversed(self.readings))
        self.assertEqual(latest, date(2026, 12, 23))

    def test_filter_includes_midnight_in_new_day(self) -> None:
        selected = filter_by_date(self.readings, date(2026, 12, 23))
        self.assertEqual(len(selected), 4)
        self.assertEqual(calculate_total_energy(selected), Decimal("0.365"))
        self.assertEqual(selected[0].timestamp.hour, 0)

    def test_datetime_does_not_silently_match_an_empty_day(self) -> None:
        with self.assertRaisesRegex(ValueError, "target_date"):
            filter_by_date(self.readings, datetime(2026, 12, 23))

    def test_group_energy_by_appliance(self) -> None:
        self.assertEqual(
            calculate_energy_by_appliance(self.readings),
            {
                "aircon": Decimal("0.66"),
                "fridge": Decimal("0.005"),
                "lights": Decimal("0.02"),
            },
        )

    def test_daily_energy_uses_local_dates(self) -> None:
        self.assertEqual(
            calculate_daily_energy(self.readings),
            {
                date(2026, 12, 22): Decimal("0.32"),
                date(2026, 12, 23): Decimal("0.365"),
            },
        )

    def test_hourly_energy_for_selected_day(self) -> None:
        today = filter_by_date(self.readings, date(2026, 12, 23))
        self.assertEqual(calculate_hourly_energy(today), {0: Decimal("0.365")})

    def test_hourly_energy_across_different_hours(self) -> None:
        self.assertEqual(
            calculate_hourly_energy(self.readings),
            {23: Decimal("0.32"), 0: Decimal("0.365")},
        )

    def test_empty_readings(self) -> None:
        readings = validate_readings([])
        self.assertEqual(readings, ())
        self.assertIsNone(get_latest_date(readings))
        self.assertEqual(filter_by_date(readings, date(2026, 12, 23)), ())
        self.assertEqual(calculate_total_energy(readings), Decimal("0"))
        self.assertEqual(calculate_energy_by_appliance(readings), {})
        self.assertEqual(calculate_daily_energy(readings), {})
        self.assertEqual(calculate_hourly_energy(readings), {})

    def test_zero_consumption(self) -> None:
        readings = validate_readings([make_reading(watts=0, energy_kwh=0)])
        self.assertEqual(calculate_total_energy(readings), Decimal("0"))
        self.assertEqual(
            calculate_energy_by_appliance(readings), {"aircon": Decimal("0")}
        )

    def test_aggregation_is_independent_of_input_order(self) -> None:
        for aggregate in (
            calculate_total_energy,
            calculate_daily_energy,
            calculate_energy_by_appliance,
            calculate_hourly_energy,
        ):
            with self.subTest(function=aggregate.__name__):
                expected = aggregate(self.readings)
                self.assertEqual(aggregate(reversed(self.readings)), expected)


if __name__ == "__main__":
    unittest.main()
