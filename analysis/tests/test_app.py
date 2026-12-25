"""Exercise the confirmed HTTP contract using isolated SQLite databases."""

import sqlite3
import unittest
from contextlib import closing
from datetime import date, datetime
from time import perf_counter
from unittest.mock import patch

from flask import Response
from flask.testing import FlaskClient

from analysis.app import create_app
from analysis.config import MALAYSIA_TIME
from analysis.pipeline import AnalysisResult, analyze_readings
from analysis.tests.database_fixtures import ReadingsDatabaseTestCase
from analysis.tests.fixtures import (
    make_batch,
    make_default_preload,
    make_history,
    make_reading,
)


class AnalysisApiTests(ReadingsDatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = create_app(self.database_path)
        self.client = self.app.test_client()

    def assert_success(self) -> AnalysisResult:
        """Check the successful HTTP response and all four field types."""
        response = self.client.get("/analysis")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/json")
        result = response.get_json()
        self.assertIsInstance(result, dict)
        self.assertEqual(set(result), {"cost", "peakHour", "tip", "forecast"})
        self.assertIn(type(result["cost"]), (int, float))
        self.assertIsInstance(result["peakHour"], str)
        self.assertIsInstance(result["tip"], str)
        if result["forecast"] is not None:
            self.assertIn(type(result["forecast"]), (int, float))
        return result

    def assert_error(
        self, response: Response, status: int, message: str
    ) -> None:
        """Check an error body stays separate from the dashboard payload."""
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.mimetype, "application/json")
        self.assertEqual(response.get_json(), {"error": message})

    def assert_database_unavailable(self, client: FlaskClient) -> None:
        """Check that a storage failure logs a warning and returns HTTP 503."""
        with self.assertLogs(client.application.logger, level="WARNING"):
            response = client.get("/analysis")
        self.assert_error(response, 503, "Analysis database unavailable")

    def test_root_redirects_to_analysis(self) -> None:
        response = self.client.get("/", follow_redirects=True)
        self.assertEqual([step.status_code for step in response.history], [302])
        self.assertEqual(response.request.path, "/analysis")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), analyze_readings([]))

    def test_favicon_returns_no_content(self) -> None:
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.data, b"")

    def test_full_preload_matches_pipeline(self) -> None:
        readings = make_default_preload(date(2026, 12, 25))
        self.assertEqual(len(readings), 14_755)
        self.insert_readings(readings)
        before = self.stored_readings()

        result = self.assert_success()

        self.assertEqual(result, analyze_readings(readings))
        self.assertEqual(result["cost"], 3.0)
        self.assertEqual(result["forecast"], 120.0)
        self.assertEqual(self.stored_readings(), before)

    def test_empty_table_returns_no_data_result(self) -> None:
        self.assertEqual(self.assert_success(), analyze_readings([]))

    def test_valid_zero_bill_and_forecast_are_numeric(self) -> None:
        today = date(2026, 12, 25)
        midnight = datetime(2026, 12, 25, tzinfo=MALAYSIA_TIME)
        self.insert_readings(make_history(today, 7, 0) + make_batch(midnight))

        result = self.assert_success()

        self.assertEqual(result["cost"], 0.0)
        self.assertEqual(result["forecast"], 0.0)
        self.assertEqual(result["peakHour"], "N/A")

    def test_insufficient_history_and_updated_readings(self) -> None:
        first = make_reading(energy_kwh=2)
        self.insert_readings([first])
        initial = self.assert_success()
        self.assertEqual(initial["cost"], 1.0)
        self.assertIsNone(initial["forecast"])

        second = make_reading(timestamp="2026-12-22T12:04:00Z", energy_kwh=1)
        self.insert_readings([second])
        updated = self.assert_success()
        self.assertEqual(updated, analyze_readings([first, second]))
        self.assertEqual(updated["cost"], 1.5)
        self.assertIsNone(updated["forecast"])

    def test_missing_database_returns_unavailable(self) -> None:
        missing = self.database_path.with_name("missing.db")
        self.assert_database_unavailable(create_app(missing).test_client())
        self.assertFalse(missing.exists())

    def test_incompatible_database_returns_unavailable(self) -> None:
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("DROP TABLE readings")

        self.assert_database_unavailable(self.client)

    def test_database_lock_returns_before_timeout_and_recovers(self) -> None:
        self.insert_readings([make_reading()])
        with closing(sqlite3.connect(self.database_path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            start = perf_counter()
            self.assert_database_unavailable(self.client)
            elapsed = perf_counter() - start

        self.assertLess(elapsed, 5.0, "Database lock exceeded M2's timeout")
        self.assert_success()

    def test_unexpected_failure_logs_private_details(self) -> None:
        with patch(
            "analysis.app.analyze_readings",
            side_effect=RuntimeError("private diagnostic details"),
        ), self.assertLogs(self.app.logger, level="ERROR") as logs:
            response = self.client.get("/analysis")

        self.assert_error(response, 500, "Internal analysis error")
        self.assertIn("private diagnostic details", "\n".join(logs.output))
        self.assert_success()

    def test_post_is_not_supported(self) -> None:
        self.assertEqual(self.client.post("/analysis").status_code, 405)


if __name__ == "__main__":
    unittest.main()
