"""Read the analysis window from M4's SQLite database without writing."""

import sqlite3
from contextlib import closing
from datetime import timedelta, timezone
from pathlib import Path

from .config import DATABASE_PATH, HISTORY_DAYS
from .energy import to_malaysia_time

_SELECT_READINGS = (
    "SELECT appliance, timestamp, watts, energy_kwh FROM readings"
)


class DataLoadError(RuntimeError):
    """The database could not supply the requested analysis window."""


def _connect_read_only(path: Path) -> sqlite3.Connection:
    """Open an existing database without allowing creation or writes."""
    # Leave time to return an HTTP 503 before M2's five-second timeout.
    connection = sqlite3.connect(
        f"{path.as_uri()}?mode=ro", uri=True, timeout=2.0
    )
    connection.row_factory = sqlite3.Row
    return connection


def _utc_bounds(timestamp: str) -> tuple[str, str]:
    """Return the inclusive start and exclusive end of the MYT window."""
    midnight = to_malaysia_time(timestamp).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start = midnight - timedelta(days=HISTORY_DAYS)
    end = midnight + timedelta(days=1)

    # Compare second prefixes so both Z and +00:00 suffixes, including
    # fractional seconds just before midnight, respect the same boundary.
    time_format = "%Y-%m-%dT%H:%M:%S"
    return (
        start.astimezone(timezone.utc).strftime(time_format),
        end.astimezone(timezone.utc).strftime(time_format),
    )


def _read_window(connection: sqlite3.Connection) -> list[dict[str, object]]:
    """Read the latest MYT day and preceding history in a single snapshot."""
    # Explicit BEGIN keeps both SELECTs consistent even during live writes.
    connection.execute("BEGIN")
    latest = connection.execute(
        f"{_SELECT_READINGS} ORDER BY timestamp DESC LIMIT 1"
    ).fetchone()
    if latest is None:
        return []

    rows = connection.execute(
        f"{_SELECT_READINGS} "
        "WHERE timestamp >= ? AND timestamp < ? "
        "ORDER BY timestamp, appliance",
        _utc_bounds(latest["timestamp"]),
    )
    readings = [dict(row) for row in rows]
    if not readings:
        raise ValueError("latest timestamp is outside the analysis window")
    return readings


def load_readings(
    database_path: str | Path = DATABASE_PATH,
) -> list[dict[str, object]]:
    """Load raw reading dictionaries suitable for analyze_readings.

    The latest simulated timestamp determines the date window, not the
    computer's clock. The default path is absolute; a relative override
    is resolved against the caller's working directory.

    Return an empty list only when the existing readings table is empty.
    Raise DataLoadError with database context if the file, schema or date
    window cannot be read. Reading validation remains in the pure pipeline.
    """
    path = Path(database_path)
    try:
        path = path.expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError("database file is missing or not a file")
        with closing(_connect_read_only(path)) as connection:
            return _read_window(connection)
    except (OSError, sqlite3.Error, ValueError, OverflowError) as exc:
        raise DataLoadError(
            f"Cannot load readings from {path}: {exc}"
        ) from exc
