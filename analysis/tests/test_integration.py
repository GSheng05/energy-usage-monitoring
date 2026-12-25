"""Verify the SQLite-to-analysis result using the existing pure pipeline."""

import unittest
from datetime import date, datetime, timedelta

from analysis.config import APPLIANCE_COUNT, HISTORY_DAYS, MALAYSIA_TIME
from analysis.data_loader import DataLoadError, load_readings
from analysis.pipeline import AnalysisResult, analyze_readings
from analysis.tests.database_fixtures import ReadingsDatabaseTestCase
from analysis.tests.fixtures import (
    RawReading,
    make_batch,
    make_day_readings,
    make_history,
    make_reading,
)


class DatabaseAnalysisTests(ReadingsDatabaseTestCase):
    def assert_matches_direct_analysis(
        self,
        readings: list[RawReading],
        *,
        live_start: datetime | None = None,
        expected_count: int | None = None,
    ) -> AnalysisResult:
        """Compare all four fields with analysis of the original readings."""
        loaded = load_readings(self.database_path)
        if expected_count is not None:
            self.assertEqual(len(loaded), expected_count)
        result = analyze_readings(loaded, live_start=live_start)
        self.assertEqual(
            result, analyze_readings(readings, live_start=live_start)
        )
        return result

    def test_complete_preload_and_first_live_batch(self) -> None:
        today = date(2026, 12, 25)
        start = datetime(2026, 12, 25, 17, 30, tzinfo=MALAYSIA_TIME)
        history = make_history(today, HISTORY_DAYS)
        partial_day = make_day_readings(today, daily_energy_kwh=6)[:355]
        initial = history + partial_day
        self.insert_readings(initial)

        result = self.assert_matches_direct_analysis(
            initial, live_start=start, expected_count=14_755
        )
        self.assertEqual(result["cost"], 3.0)
        self.assertEqual(result["peakHour"], "00:00")
        self.assertIn("air conditioner", result["tip"])
        self.assertEqual(result["forecast"], 120.0)

        first_live = make_batch(start + timedelta(minutes=2), energy_kwh=0.2)
        self.insert_readings(first_live)
        updated = self.assert_matches_direct_analysis(
            initial + first_live, live_start=start, expected_count=14_760
        )
        self.assertEqual(updated["cost"], 3.10)
        self.assertEqual(updated["forecast"], 120.0)

    def test_missing_appliance_reading_excludes_historical_day(self) -> None:
        # Remove the first off-appliance reading from one of seven full days.
        history = make_history(date(2026, 12, 25), 7)
        self.assertEqual(history[0]["watts"], 0)
        self.assertEqual(history[0]["energy_kwh"], 0)
        readings = history[1:] + [
            make_reading(timestamp="2026-12-25T12:00:00Z", energy_kwh=2)
        ]
        self.insert_readings(readings)

        result = self.assert_matches_direct_analysis(readings)
        self.assertEqual(result["cost"], 1.0)
        self.assertIsNone(result["forecast"])

    def test_missing_whole_batch_excludes_historical_day(self) -> None:
        history = make_history(date(2026, 12, 25), 7)
        missing_timestamp = history[APPLIANCE_COUNT]["timestamp"]
        readings = [
            row for row in history if row["timestamp"] != missing_timestamp
        ] + [make_reading(timestamp="2026-12-25T12:00:00Z")]
        self.insert_readings(readings)

        result = self.assert_matches_direct_analysis(readings)
        self.assertIsNone(result["forecast"])

    def test_friday_to_saturday_rollover_updates_forecast(self) -> None:
        friday = date(2026, 12, 25)
        start = datetime(2026, 12, 25, 17, 30, tzinfo=MALAYSIA_TIME)
        history = make_history(friday, 6)
        friday_readings = make_day_readings(
            friday, transition_minutes=17 * 60 + 30, daily_energy_kwh=10
        )
        self.insert_readings(history + friday_readings)

        before = self.assert_matches_direct_analysis(
            history + friday_readings, live_start=start
        )
        self.assertEqual(before["cost"], 5.0)
        self.assertIsNone(before["forecast"])

        midnight = datetime(2026, 12, 26, tzinfo=MALAYSIA_TIME)
        saturday = make_batch(midnight, energy_kwh=2)
        self.assertEqual(saturday[0]["timestamp"], "2026-12-25T16:00:00Z")
        self.insert_readings(saturday)
        all_readings = history + friday_readings + saturday

        result = self.assert_matches_direct_analysis(
            all_readings, live_start=start
        )
        self.assertEqual(result["cost"], 1.0)
        self.assertEqual(result["peakHour"], "00:00")
        # Six 8 kWh days and Friday's 10 kWh now qualify for the forecast.
        self.assertEqual(result["forecast"], 124.29)
        self.assertEqual(
            self.assert_matches_direct_analysis(all_readings), result
        )

    def test_valid_zero_bill_is_not_an_unavailable_database(self) -> None:
        today = date(2026, 12, 25)
        readings = make_history(today, 7, daily_energy_kwh=0)
        readings += make_batch(datetime(2026, 12, 25, tzinfo=MALAYSIA_TIME))
        self.insert_readings(readings)

        result = self.assert_matches_direct_analysis(readings)
        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["forecast"], 0.0)
        self.assertEqual(result["peakHour"], "N/A")
        self.assertEqual(
            result["tip"], "No electricity consumption recorded today."
        )

    def test_reading_twice_leaves_all_database_rows_unchanged(self) -> None:
        history = make_history(date(2026, 12, 25), HISTORY_DAYS + 1)
        readings = history + [make_reading(timestamp="2026-12-25T12:00:00Z")]
        self.insert_readings(readings)
        before = self.stored_readings()

        first = load_readings(self.database_path)
        second = load_readings(self.database_path)

        self.assertEqual(first, second)
        self.assertEqual(self.stored_readings(), before)
        self.assertLess(len(first), len(before))
        self.assertEqual(analyze_readings(first), analyze_readings(readings))

    def test_empty_database_returns_empty_result(self) -> None:
        self.assert_matches_direct_analysis([])

    def test_database_failure_is_not_a_zero_bill(self) -> None:
        unavailable = self.database_path.with_name("unavailable.db")
        with self.assertRaises(DataLoadError):
            analyze_readings(load_readings(unavailable))
        self.assertFalse(unavailable.exists())


if __name__ == "__main__":
    unittest.main()
