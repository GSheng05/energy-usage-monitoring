"""Verify the read-only loader using M4's schema and isolated files."""

import os
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from analysis import config
from analysis.data_loader import (
    DataLoadError,
    _connect_read_only,
    load_readings,
)
from analysis.energy import to_malaysia_time, validate_readings
from analysis.tests.database_fixtures import ReadingsDatabaseTestCase
from analysis.tests.fixtures import make_reading


class DataLoaderTests(ReadingsDatabaseTestCase):
    def test_custom_path_returns_four_fields(self) -> None:
        reading = make_reading(watts=0, energy_kwh=0.02)
        self.insert_readings([reading])

        result = load_readings(str(self.database_path))

        self.assertEqual(result, [reading])
        self.assertEqual(len(validate_readings(result)), 1)

    def test_paths_from_an_alternate_working_directory(self) -> None:
        root = Path(config.__file__).resolve().parents[1]
        expected = root / "node-red" / "readings.db"
        self.assertEqual(config.DATABASE_PATH, expected)
        self.assertTrue(config.DATABASE_PATH.is_absolute())
        reading = make_reading()
        self.insert_readings([reading])

        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.database_path.parent)
        self.assertEqual(load_readings(self.database_path), [reading])
        self.assertEqual(load_readings(Path("readings.db")), [reading])

    def test_myt_window_includes_boundary_excludes_older_rows(self) -> None:
        # Latest date is December 26 MYT; the first included date is Nov 26.
        # The UTC boundary is therefore November 25 at 16:00.
        old = make_reading(timestamp="2026-11-25T15:59:59.999999Z")
        first = make_reading(timestamp="2026-11-25T16:00:00Z")
        first_fraction = make_reading(timestamp="2026-11-25T16:00:00.000001Z")
        first_offset = make_reading(
            appliance="fridge", timestamp="2026-11-25T16:00:00+00:00"
        )
        last_friday = make_reading(timestamp="2026-12-25T15:59:59.999999Z")
        saturday = make_reading(timestamp="2026-12-25T16:00:00Z")
        expected = [first, first_fraction, first_offset, last_friday, saturday]
        self.insert_readings([saturday, old, *reversed(expected[:-1])])

        result = load_readings(self.database_path)

        self.assertCountEqual(result, expected)
        self.assertNotIn(old, result)
        self.assertEqual(len(validate_readings(result)), len(expected))

    def test_fractional_latest_timestamp_before_midnight(self) -> None:
        # 15:59:59.999999 UTC still belongs to Friday in MYT.
        first_friday_window = make_reading(timestamp="2026-11-24T16:00:00Z")
        latest = make_reading(timestamp="2026-12-25T15:59:59.999999Z")
        self.insert_readings([latest, first_friday_window])

        self.assertCountEqual(
            load_readings(self.database_path), [first_friday_window, latest]
        )

    def test_existing_empty_table(self) -> None:
        self.assertEqual(load_readings(self.database_path), [])

    def test_missing_file_stays_missing(self) -> None:
        missing = self.database_path.with_name("missing.db")

        with self.assertRaisesRegex(DataLoadError, "missing.db"):
            load_readings(missing)

        self.assertFalse(missing.exists())

    def test_missing_table_reports_database_context(self) -> None:
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("DROP TABLE readings")

        with self.assertRaisesRegex(
            DataLoadError, "no such table: readings"
        ) as error:
            load_readings(self.database_path)

        self.assertIn(str(self.database_path), str(error.exception))

    def test_incompatible_empty_schema_is_not_empty_data(self) -> None:
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(
                "DROP TABLE readings; CREATE TABLE readings (timestamp TEXT);"
            )

        with self.assertRaisesRegex(DataLoadError, "no such column"):
            load_readings(self.database_path)

    def test_non_database_file_is_rejected(self) -> None:
        invalid = self.database_path.with_name("invalid.db")
        content = b"not a SQLite database"
        invalid.write_bytes(content)

        with self.assertRaisesRegex(DataLoadError, "invalid.db"):
            load_readings(invalid)

        self.assertEqual(invalid.read_bytes(), content)

    def test_unavailable_connection_reports_context(self) -> None:
        with patch(
            "analysis.data_loader._connect_read_only",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            with self.assertRaisesRegex(
                DataLoadError, "database is locked"
            ) as error:
                load_readings(self.database_path)

        self.assertIn(str(self.database_path), str(error.exception))
        self.assertIsInstance(
            error.exception.__cause__, sqlite3.OperationalError
        )

    def test_invalid_latest_timestamp_raises_error(self) -> None:
        self.insert_readings([make_reading(timestamp="invalid")])
        with self.assertRaisesRegex(DataLoadError, "invalid UTC timestamp"):
            load_readings(self.database_path)

    def test_reader_connection_rejects_writes(self) -> None:
        reading = make_reading()
        self.insert_readings([reading])
        with closing(_connect_read_only(self.database_path)) as connection:
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                connection.execute("DELETE FROM readings")

        self.assertEqual(self.stored_readings(), [reading])

    def test_reader_closes_after_success_and_failure(self) -> None:
        for timestamp in ("2026-12-22T12:02:00Z", "invalid"):
            with self.subTest(timestamp=timestamp):
                self.insert_readings([make_reading(timestamp=timestamp)])
                connection = _connect_read_only(self.database_path)
                with patch(
                    "analysis.data_loader._connect_read_only",
                    return_value=connection,
                ):
                    if timestamp == "invalid":
                        with self.assertRaises(DataLoadError):
                            load_readings(self.database_path)
                    else:
                        load_readings(self.database_path)
                with self.assertRaisesRegex(
                    sqlite3.ProgrammingError, "closed"
                ):
                    connection.execute("SELECT 1")

    def test_read_snapshot_is_unchanged_by_concurrent_writer(self) -> None:
        # WAL allows an independent writer to commit during the read snapshot.
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute("PRAGMA journal_mode=WAL").fetchone()
        latest = make_reading(timestamp="2026-12-25T15:58:00Z")
        backfill = make_reading(timestamp="2026-12-25T15:56:00Z")
        self.insert_readings([latest])

        def commit_after_latest(timestamp: object) -> datetime:
            self.insert_readings([backfill])
            return to_malaysia_time(timestamp)

        with patch(
            "analysis.data_loader.to_malaysia_time",
            side_effect=commit_after_latest,
        ):
            self.assertEqual(load_readings(self.database_path), [latest])

        self.assertCountEqual(
            load_readings(self.database_path), [latest, backfill]
        )


if __name__ == "__main__":
    unittest.main()
