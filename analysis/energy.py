"""Pure functions for validating, filtering and aggregating energy readings."""

from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Mapping
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache, reduce
from operator import add, attrgetter
from typing import NamedTuple, TypeAlias, TypeVar

from .config import APPLIANCES, MALAYSIA_TIME

Number: TypeAlias = int | float | Decimal
_K = TypeVar("_K", bound=Hashable)


class Reading(NamedTuple):
    """Immutable, validated reading with a Malaysia-time timestamp."""

    appliance: str
    timestamp: datetime
    watts: Decimal
    energy_kwh: Decimal


def as_nonnegative_decimal(value: object, field: str) -> Decimal:
    """Convert a finite, non-negative number to Decimal.

    Reject booleans and strings, which are not numbers in the reading
    interface. The field name identifies the invalid value.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{field} must be a number")

    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError(f"{field} must be finite and non-negative")
    return number


def to_malaysia_time(timestamp: object) -> datetime:
    """Parse a simulator timestamp ending in Z or +00:00 into Malaysia time."""
    if not isinstance(timestamp, str):
        raise ValueError(f"invalid UTC timestamp: {timestamp!r}")
    return _parse_utc_timestamp(timestamp)


# SQLite orders the five appliance readings for each timestamp together.
@lru_cache(maxsize=1)
def _parse_utc_timestamp(timestamp: str) -> datetime:
    """Reuse the last immutable MYT value across consecutive readings."""
    # %f rejects excess precision instead of silently merging distinct keys.
    pattern = "%Y-%m-%dT%H:%M:%S" + (".%f" if "." in timestamp else "") + "%z"
    try:
        parsed = datetime.strptime(timestamp, pattern)
        if parsed.tzinfo != timezone.utc:
            raise ValueError("expected a zero UTC offset")
        return parsed.astimezone(MALAYSIA_TIME)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"invalid UTC timestamp: {timestamp!r}") from exc


def validate_reading(reading: Mapping[str, object]) -> Reading:
    """Validate the four-field input and return a new immutable reading."""
    if not isinstance(reading, Mapping):
        raise ValueError("reading must be a mapping")

    missing_fields = [key for key in Reading._fields if key not in reading]
    if missing_fields:
        raise ValueError(
            f"missing reading fields: {', '.join(missing_fields)}"
        )

    appliance = reading["appliance"]
    if not isinstance(appliance, str) or appliance not in APPLIANCES:
        raise ValueError(f"unknown appliance: {appliance!r}")

    return Reading(
        appliance=appliance,
        timestamp=to_malaysia_time(reading["timestamp"]),
        watts=as_nonnegative_decimal(reading["watts"], "watts"),
        energy_kwh=as_nonnegative_decimal(reading["energy_kwh"], "energy_kwh"),
    )


def validate_readings(
    readings: Iterable[Mapping[str, object]],
) -> tuple[Reading, ...]:
    """Validate a batch while preserving input and rejecting duplicates.

    Duplicate appliance/timestamp pairs are rejected because they represent
    the same interval in the SQLite primary key.
    """
    validated: list[Reading] = []
    seen: set[tuple[str, datetime]] = set()

    for index, raw_reading in enumerate(readings):
        try:
            reading = validate_reading(raw_reading)
        except ValueError as exc:
            raise ValueError(f"reading at index {index}: {exc}") from exc

        key = (reading.appliance, reading.timestamp)
        if key in seen:
            raise ValueError(
                f"reading at index {index}: duplicate reading for "
                f"{reading.appliance!r} at {reading.timestamp.isoformat()}"
            )
        seen.add(key)
        validated.append(reading)

    return tuple(validated)


def get_latest_date(readings: Iterable[Reading]) -> date | None:
    """Return the latest simulated Malaysia-time date, or None if empty."""
    latest = max(map(attrgetter("timestamp"), readings), default=None)
    return latest.date() if latest is not None else None


def filter_by_date(
    readings: Iterable[Reading], target_date: date
) -> tuple[Reading, ...]:
    """Return readings whose local timestamps fall on the requested date."""
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise ValueError("target_date must be a date without a time")

    def on_target_date(reading: Reading) -> bool:
        return reading.timestamp.date() == target_date

    return tuple(filter(on_target_date, readings))


def calculate_total_energy(readings: Iterable[Reading]) -> Decimal:
    """Sum the simulator's interval energy values in kWh."""
    # Instantaneous watts can be zero after an active interval.
    return reduce(add, map(attrgetter("energy_kwh"), readings), Decimal("0"))


def _aggregate_energy(
    readings: Iterable[Reading], key: Callable[[Reading], _K]
) -> dict[_K, Decimal]:
    """Group interval energy by a supplied key without modifying the input."""
    totals: dict[_K, Decimal] = defaultdict(Decimal)
    for reading in readings:
        totals[key(reading)] += reading.energy_kwh
    return dict(totals)


def calculate_energy_by_appliance(
    readings: Iterable[Reading],
) -> dict[str, Decimal]:
    """Return total kWh for each appliance present in the supplied readings."""
    return _aggregate_energy(readings, lambda reading: reading.appliance)


def calculate_daily_energy(readings: Iterable[Reading]) -> dict[date, Decimal]:
    """Return total kWh grouped by the Malaysia-time date of each reading."""
    return _aggregate_energy(
        readings, lambda reading: reading.timestamp.date()
    )


def calculate_hourly_energy(readings: Iterable[Reading]) -> dict[int, Decimal]:
    """Return kWh grouped by local hour (0-23) across the supplied readings.

    Filter by date first when analysing a single simulated day. As agreed in
    the interface, interval energy belongs to the timestamp's local hour.
    """
    return _aggregate_energy(readings, lambda reading: reading.timestamp.hour)
