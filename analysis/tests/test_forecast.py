"""Tests for history coverage, configurable tariffs and forecast costs."""

import unittest
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from analysis.config import APPLIANCE_COUNT, MALAYSIA_TIME
from analysis.energy import validate_readings
from analysis.forecast import calculate_forecast
from analysis.tests.fixtures import (
    PRELOAD_MINUTES,
    PRELOAD_ROWS_TODAY,
    RawReading,
    make_batch,
    make_day_readings,
    make_history,
    without_batch,
)

_TODAY = date(2026, 12, 23)
_DAY = timedelta(days=1)
_MIDNIGHT = datetime.combine(_TODAY, time.min, tzinfo=MALAYSIA_TIME)


def _today() -> list[RawReading]:
    return make_batch(_MIDNIGHT, energy_kwh=100)


class ForecastTests(unittest.TestCase):
    def test_default_preload_and_midnight_rollover(self) -> None:
        start = datetime(2026, 12, 23, 17, 30, tzinfo=MALAYSIA_TIME)
        history = make_history(_TODAY, 30)
        transition = make_day_readings(
            _TODAY, transition_minutes=PRELOAD_MINUTES, daily_energy_kwh=10
        )
        self.assertEqual(len(history) + PRELOAD_ROWS_TODAY, 14_755)
        for count in (0, APPLIANCE_COUNT):
            end = PRELOAD_ROWS_TODAY + count
            rows = validate_readings(history + transition[:end])
            self.assertEqual(calculate_forecast(rows), Decimal("120.00"))

        midnight = make_batch(_MIDNIGHT + _DAY, energy_kwh=0.028)
        rows = validate_readings(history + transition + midnight)
        # The completed 10 kWh day replaces an 8 kWh day in the window.
        for known_start in (None, start):
            self.assertEqual(
                calculate_forecast(rows, live_start=known_start),
                Decimal("121.00"),
            )

    def test_no_history(self) -> None:
        self.assertIsNone(calculate_forecast([]))
        self.assertIsNone(calculate_forecast(validate_readings(_today())))

    def test_six_complete_days_are_insufficient(self) -> None:
        readings = validate_readings(make_history(_TODAY, 6) + _today())
        self.assertIsNone(calculate_forecast(readings))

    def test_seven_complete_days_produce_expected_cost(self) -> None:
        readings = validate_readings(make_history(_TODAY, 7) + _today())
        self.assertEqual(calculate_forecast(readings), Decimal("120.00"))
        self.assertEqual(
            calculate_forecast(reversed(readings)), Decimal("120.00")
        )

    def test_forecast_uses_the_configurable_tariff(self) -> None:
        readings = validate_readings(make_history(_TODAY, 7) + _today())
        self.assertEqual(
            calculate_forecast(readings, Decimal("0.65")), Decimal("156.00")
        )
        self.assertEqual(calculate_forecast(readings, 0), Decimal("0.00"))

    def test_invalid_tariff_rejected_even_without_history(self) -> None:
        for tariff in (-1, float("inf"), True, "0.5"):
            with self.subTest(tariff=tariff):
                with self.assertRaisesRegex(ValueError, "tariff"):
                    calculate_forecast([], tariff)

    def test_last_thirty_calendar_days_only(self) -> None:
        extra = make_day_readings(
            _TODAY - 31 * _DAY, daily_energy_kwh=1000
        )
        current_day = make_day_readings(_TODAY, daily_energy_kwh=1000)
        readings = validate_readings(
            extra + make_history(_TODAY, 30) + current_day
        )
        self.assertEqual(calculate_forecast(readings), Decimal("120.00"))

    def test_missing_days_do_not_extend_window(self) -> None:
        extra = make_day_readings(_TODAY - 31 * _DAY)
        readings = validate_readings(
            extra + make_history(_TODAY, 6) + _today()
        )
        self.assertIsNone(calculate_forecast(readings))

    def test_complete_current_day_is_not_used(self) -> None:
        readings = validate_readings(
            make_history(_TODAY, 6) + make_day_readings(_TODAY)
        )
        self.assertIsNone(calculate_forecast(readings))

    def test_complete_zero_energy_days_are_included(self) -> None:
        zero_day = make_day_readings(_TODAY - 7 * _DAY, daily_energy_kwh=0)
        readings = validate_readings(
            zero_day + make_history(_TODAY, 6) + _today()
        )
        self.assertEqual(calculate_forecast(readings), Decimal("102.86"))

    def test_all_zero_history_produces_valid_zero_cost(self) -> None:
        readings = validate_readings(make_history(_TODAY, 7, 0) + _today())
        self.assertEqual(calculate_forecast(readings), Decimal("0.00"))

    def test_rounds_only_the_projected_cost(self) -> None:
        readings = validate_readings(make_history(_TODAY, 7, 0.001) + _today())
        self.assertEqual(calculate_forecast(readings), Decimal("0.02"))


class ForecastCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.day = _TODAY - 7 * _DAY
        self.other_days = make_history(_TODAY, 6) + _today()

    def _forecast_for_day(self, rows: list[RawReading]) -> Decimal | None:
        return calculate_forecast(validate_readings(rows + self.other_days))

    def test_shifted_historical_day_is_incomplete(self) -> None:
        rows = make_day_readings(self.day, first_offset_minutes=1)
        self.assertEqual(len(rows), 480)
        self.assertIsNone(self._forecast_for_day(rows))

    def test_missing_off_appliance_excludes_day(self) -> None:
        rows = make_day_readings(self.day)
        self.assertIsNone(self._forecast_for_day(rows[:-1]))

    def test_missing_entire_batch_excludes_day(self) -> None:
        rows = make_day_readings(self.day)
        self.assertIsNone(self._forecast_for_day(without_batch(rows, 1)))

    def test_missing_start_or_end_excludes_day(self) -> None:
        rows = make_day_readings(self.day)
        for index in (0, -1):
            with self.subTest(missing_batch=index):
                partial = without_batch(rows, index)
                self.assertIsNone(self._forecast_for_day(partial))

    def test_correct_row_count_with_wrong_timestamp(self) -> None:
        rows = make_day_readings(self.day)
        for row in rows[APPLIANCE_COUNT : 2 * APPLIANCE_COUNT]:
            row["timestamp"] = row["timestamp"].replace(":15:00Z", ":16:00Z")
        self.assertEqual(len(rows), 480)
        self.assertIsNone(self._forecast_for_day(rows))

    def test_incomplete_day_energy_does_not_distort_average(self) -> None:
        rows = make_day_readings(self.day - _DAY, daily_energy_kwh=1000)
        readings = validate_readings(
            rows[:-1] + make_history(_TODAY, 7) + _today()
        )
        self.assertEqual(calculate_forecast(readings), Decimal("120.00"))

    def test_live_day_supports_aligned_and_offset_timestamps(self) -> None:
        for offset in (0, 1):
            with self.subTest(offset=offset):
                rows = make_day_readings(
                    self.day, interval_minutes=2, first_offset_minutes=offset
                )
                self.assertEqual(len(rows), 3600)
                self.assertEqual(
                    self._forecast_for_day(rows), Decimal("120.00")
                )

    def test_live_day_with_gap_is_incomplete(self) -> None:
        rows = make_day_readings(self.day, interval_minutes=2)
        self.assertIsNone(self._forecast_for_day(without_batch(rows, 10)))
        # Without historical evidence, a gap after midnight is ambiguous.
        self.assertIsNone(self._forecast_for_day(without_batch(rows, 1)))

    def test_transition_day_with_aligned_or_shortened_step(self) -> None:
        for minute in (12 * 60, 12 * 60 + 7, 17 * 60 + 31):
            with self.subTest(transition_minutes=minute):
                rows = make_day_readings(self.day, transition_minutes=minute)
                self.assertEqual(
                    self._forecast_for_day(rows), Decimal("120.00")
                )

    def test_transition_day_with_missing_live_batch(self) -> None:
        rows = make_day_readings(self.day, transition_minutes=12 * 60 + 7)
        self.assertIsNone(self._forecast_for_day(without_batch(rows, -4)))

    def test_early_transition_with_previous_historical_day(self) -> None:
        transition = _TODAY - _DAY
        rows = make_day_readings(transition, transition_minutes=5)
        previous = make_history(transition, 6)
        readings = validate_readings(previous + rows + _today())
        self.assertEqual(calculate_forecast(readings), Decimal("120.00"))

    def test_ambiguous_early_live_gap_is_excluded(self) -> None:
        transition = _TODAY - _DAY
        rows = make_day_readings(transition, interval_minutes=2)
        previous = make_history(transition, 6)
        readings = validate_readings(
            previous + without_batch(rows, 1) + _today()
        )
        self.assertIsNone(calculate_forecast(readings))

    def test_known_start_distinguishes_a_missing_batch(self) -> None:
        transition = _TODAY - _DAY
        rows = make_day_readings(transition, transition_minutes=4)
        history = make_history(transition, 6)
        readings = validate_readings(history + rows + _today())
        start = datetime(2026, 12, 22, 0, 4, tzinfo=MALAYSIA_TIME)
        self.assertIsNone(calculate_forecast(readings))
        utc_start = start.astimezone(timezone.utc)
        self.assertEqual(
            calculate_forecast(readings, live_start=utc_start),
            Decimal("120.00"),
        )
        midnight = start.replace(minute=0)
        self.assertIsNone(calculate_forecast(readings, live_start=midnight))
        missing = validate_readings(
            history + without_batch(rows, 1) + _today()
        )
        self.assertIsNone(calculate_forecast(missing, live_start=start))

    def test_known_start_preserves_live_offset_on_following_day(self) -> None:
        start = datetime(2026, 12, 21, 17, 31, tzinfo=MALAYSIA_TIME)
        history = make_history(start.date(), 5)
        transition = make_day_readings(
            start.date(), transition_minutes=17 * 60 + 31
        )
        live = make_day_readings(
            _TODAY - _DAY, interval_minutes=2, first_offset_minutes=1
        )
        readings = validate_readings(history + transition + live + _today())
        self.assertEqual(
            calculate_forecast(readings, live_start=start), Decimal("120.00")
        )

    def test_naive_live_start_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            calculate_forecast([], live_start=datetime(2026, 12, 22))

    def test_late_transition_requires_next_day_live_evidence(self) -> None:
        transition = _TODAY - _DAY
        rows = make_day_readings(transition, transition_minutes=23 * 60 + 59)
        previous = make_history(transition, 6)
        live_start = make_batch(_MIDNIGHT + timedelta(minutes=1))
        verified = validate_readings(previous + rows + live_start)
        ambiguous = validate_readings(previous + rows + _today())
        self.assertEqual(calculate_forecast(verified), Decimal("120.00"))
        self.assertIsNone(calculate_forecast(ambiguous))
        incomplete = validate_readings(previous + rows + live_start[:-1])
        self.assertIsNone(calculate_forecast(incomplete))


if __name__ == "__main__":
    unittest.main()
