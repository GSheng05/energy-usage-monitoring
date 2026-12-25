"""Reusable raw readings matching the simulator's JSON format."""

from datetime import date, datetime, time, timedelta, timezone
from typing import TypedDict

from analysis.config import (
    APPLIANCES,
    APPLIANCE_COUNT,
    HISTORICAL_INTERVAL_MINUTES,
    HISTORY_DAYS,
    LIVE_INTERVAL_MINUTES,
    MALAYSIA_TIME,
)

# The historical preload includes both midnight and the 17:30 MYT batch.
PRELOAD_MINUTES = 17 * 60 + 30
PRELOAD_ROWS_TODAY = (
    PRELOAD_MINUTES // HISTORICAL_INTERVAL_MINUTES + 1
) * APPLIANCE_COUNT


class RawReading(TypedDict):
    """Four fields from the simulator's shared reading contract."""

    appliance: str
    timestamp: str
    watts: int | float
    energy_kwh: int | float


def make_reading(
    appliance: str = "aircon",
    timestamp: str = "2026-12-22T12:02:00Z",
    watts: int | float = 1200,
    energy_kwh: int | float = 0.04,
) -> RawReading:
    """Create a fresh sample reading that can be modified for tests."""
    return {
        "appliance": appliance,
        "timestamp": timestamp,
        "watts": watts,
        "energy_kwh": energy_kwh,
    }


def aircon_example() -> list[RawReading]:
    """Return the documented simulator example totalling exactly 0.10 kWh."""
    return [
        make_reading(timestamp="2026-12-22T12:00:00Z", energy_kwh=0),
        make_reading(timestamp="2026-12-22T12:02:00Z"),
        make_reading(timestamp="2026-12-22T12:04:00Z"),
        make_reading(
            timestamp="2026-12-22T12:06:00Z", watts=0, energy_kwh=0.02
        ),
    ]


def mixed_interval_readings() -> list[RawReading]:
    """Return historical (15-min) and live (2-min) readings around midnight."""
    return [
        make_reading(timestamp="2026-12-22T15:45:00Z", energy_kwh=0.3),
        make_reading(timestamp="2026-12-22T16:00:00Z", energy_kwh=0.3),
        make_reading(timestamp="2026-12-22T16:02:00Z", energy_kwh=0.04),
        make_reading(
            timestamp="2026-12-22T16:04:00Z", watts=0, energy_kwh=0.02
        ),
        make_reading(
            appliance="fridge",
            timestamp="2026-12-22T16:02:00Z",
            watts=150,
            energy_kwh=0.005,
        ),
        make_reading(
            appliance="lights",
            timestamp="2026-12-22T15:45:00Z",
            watts=80,
            energy_kwh=0.02,
        ),
    ]


def make_batch(
    moment: datetime, energy_kwh: int | float = 0
) -> list[RawReading]:
    """Build one five-appliance batch with any energy assigned to aircon."""
    timestamp = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [
        make_reading(
            appliance=appliance,
            timestamp=timestamp,
            watts=0,
            energy_kwh=energy_kwh if appliance == "aircon" else 0,
        )
        for appliance in APPLIANCES
    ]


def make_day_readings(
    day: date,
    *,
    interval_minutes: int = HISTORICAL_INTERVAL_MINUTES,
    first_offset_minutes: int = 0,
    transition_minutes: int | None = None,
    daily_energy_kwh: int | float = 8,
) -> list[RawReading]:
    """Create full appliance batches on a historical, live or transition day.

    Place the day's energy on the aircon's first reading for an exact total.
    The other readings represent off appliances and zero-energy intervals.
    """
    midnight = datetime.combine(day, time.min, tzinfo=MALAYSIA_TIME)
    offset = first_offset_minutes
    offsets = []
    if transition_minutes is not None:
        offsets.extend(
            range(0, transition_minutes, HISTORICAL_INTERVAL_MINUTES)
        )
        offset = transition_minutes
        interval_minutes = LIVE_INTERVAL_MINUTES
    offsets.extend(range(offset, 24 * 60, interval_minutes))

    readings = []
    for index, minute in enumerate(offsets):
        moment = midnight + timedelta(minutes=minute)
        energy = daily_energy_kwh if index == 0 else 0
        readings.extend(make_batch(moment, energy))
    return readings


def make_history(
    end_date: date,
    days: int,
    daily_energy_kwh: int | float = 8,
    *,
    weekend_kwh: int | float | None = None,
) -> list[RawReading]:
    """Build full days preceding end_date, optionally varying weekend use."""
    readings: list[RawReading] = []
    for offset in range(days, 0, -1):
        day = end_date - timedelta(days=offset)
        energy = daily_energy_kwh
        if weekend_kwh is not None and day.weekday() >= 5:
            energy = weekend_kwh
        readings.extend(make_day_readings(day, daily_energy_kwh=energy))
    return readings


def make_default_preload(today: date) -> list[RawReading]:
    """Build 30 full days at 8 kWh/day and 6 kWh through 17:30 today."""
    history = make_history(today, HISTORY_DAYS)
    today_rows = make_day_readings(today, daily_energy_kwh=6)
    return history + today_rows[:PRELOAD_ROWS_TODAY]


def without_batch(rows: list[RawReading], index: int) -> list[RawReading]:
    """Omit one timestamp from a fixture of full, ordered appliance batches."""
    timestamp = rows[index * APPLIANCE_COUNT]["timestamp"]
    return [row for row in rows if row["timestamp"] != timestamp]
