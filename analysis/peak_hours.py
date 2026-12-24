"""Pure peak-hour selection for a single simulated Malaysia-time day."""

from collections.abc import Iterable

from .energy import Reading, calculate_hourly_energy


def identify_peak_hour(readings: Iterable[Reading]) -> str:
    """Return the earliest highest-consumption hour as HH:00 or N/A.

    Supply validated readings filtered to the target simulated day.
    An empty day or a day with zero consumption has no peak.
    """
    hourly_energy = calculate_hourly_energy(readings)
    peak_energy = max(hourly_energy.values(), default=None)
    if not peak_energy:
        return "N/A"

    peak_hour = min(
        hour for hour, energy in hourly_energy.items() if energy == peak_energy
    )
    return f"{peak_hour:02d}:00"
