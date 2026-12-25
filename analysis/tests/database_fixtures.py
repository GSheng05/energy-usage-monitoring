"""Shared isolated database setup for loader and integration tests."""

import sqlite3
import unittest
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis.tests.fixtures import RawReading

_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "database" / "schema.sql"


class ReadingsDatabaseTestCase(unittest.TestCase):
    """Give each test a disposable database built from M4's actual schema."""

    def setUp(self) -> None:
        directory = TemporaryDirectory(prefix="analysis db #")
        self.addCleanup(directory.cleanup)
        self.database_path = Path(directory.name).resolve() / "readings.db"
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))

    def insert_readings(self, readings: Iterable[RawReading]) -> None:
        """Simulate M4 inserting a batch into the temporary database."""
        with closing(sqlite3.connect(self.database_path)) as connection:
            with connection:
                connection.executemany(
                    "INSERT INTO readings "
                    "(appliance, timestamp, watts, energy_kwh) "
                    "VALUES (:appliance, :timestamp, :watts, :energy_kwh)",
                    readings,
                )

    def stored_readings(self) -> list[dict[str, object]]:
        """Read all test rows without the analysis window for comparison."""
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM readings ORDER BY timestamp, appliance"
            )
            return [dict(row) for row in rows]
