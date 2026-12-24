"""Reusable raw readings matching the simulator's JSON format."""

from typing import TypedDict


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
