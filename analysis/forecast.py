"""Estimate future electricity cost from complete simulated days."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
from itertools import pairwise

from .config import (
    APPLIANCES,
    FORECAST_DAYS,
    HISTORICAL_INTERVAL_MINUTES,
    HISTORY_DAYS,
    LIVE_INTERVAL_MINUTES,
    MALAYSIA_TIME,
    MIN_FORECAST_HISTORY_DAYS,
    TARIFF_RATE,
)
from .cost import calculate_cost
from .energy import (
    Number,
    Reading,
    as_nonnegative_decimal,
    calculate_total_energy,
)

_APPLIANCES = frozenset(APPLIANCES)
_DAY = timedelta(days=1)
_HISTORICAL_STEP = timedelta(minutes=HISTORICAL_INTERVAL_MINUTES)
_LIVE_STEP = timedelta(minutes=LIVE_INTERVAL_MINUTES)


def _midnight(timestamp: datetime) -> datetime:
    return timestamp.replace(hour=0, minute=0, second=0, microsecond=0)


def _batch_times(readings: Iterable[Reading]) -> list[datetime]:
    """Return sorted timestamps, or an empty list for incomplete batches."""
    batches: dict[datetime, set[str]] = defaultdict(set)
    for reading in readings:
        batches[reading.timestamp].add(reading.appliance)
    if any(names != _APPLIANCES for names in batches.values()):
        return []
    return sorted(batches)


def _matches_regular_day(times: Sequence[datetime], step: timedelta) -> bool:
    """Check sorted batch times for a full historical or live day."""
    if len(times) != _DAY // step:
        return False

    # Live batches can be offset from midnight by the simulator start time.
    if step == _HISTORICAL_STEP and times[0] != _midnight(times[0]):
        return False
    return all(later - earlier == step for earlier, later in pairwise(times))


def _matches_transition_day(
    times: Sequence[datetime],
    previous_historical: bool,
    following: Sequence[Reading],
) -> bool:
    """Match M1's historical prefix, one short step and live suffix."""
    midnight = _midnight(times[0])
    if times[0] != midnight or times[-1] + _LIVE_STEP < midnight + _DAY:
        return False

    intervals = pairwise(times)
    for earlier, later in intervals:
        gap = later - earlier
        if gap == _HISTORICAL_STEP:
            continue
        if gap > _HISTORICAL_STEP:
            return False

        # A gap just after midnight could represent missing live batches.
        if earlier == midnight and (
            not previous_historical or gap % _LIVE_STEP == timedelta(0)
        ):
            return False
        if later != times[-1]:
            return all(end - start == _LIVE_STEP for start, end in intervals)

        # A transition at the final batch needs evidence from the next day.
        next_batch = times[-1] + _LIVE_STEP
        first_time = min((r.timestamp for r in following), default=None)
        if first_time != next_batch:
            return False
        return {
            r.appliance for r in following if r.timestamp == first_time
        } == _APPLIANCES
    return False


def _matches_known_schedule(
    times: Sequence[datetime], live_start: datetime
) -> bool:
    """Check every expected batch against M1's exact simulated start."""
    midnight = _midnight(times[0])
    expected = midnight
    if midnight > live_start:
        expected += (live_start - midnight) % _LIVE_STEP

    for timestamp in times:
        if timestamp != expected:
            return False
        if expected < live_start:
            expected = min(expected + _HISTORICAL_STEP, live_start)
        else:
            expected += _LIVE_STEP
    return expected >= midnight + _DAY


def _complete_days(
    readings_by_day: dict[date, list[Reading]],
    live_start: datetime | None,
) -> list[date]:
    """Return eligible MYT dates in chronological order."""
    if not readings_by_day:
        return []
    dates = sorted(readings_by_day)
    latest_date = dates[-1]
    complete: list[date] = []
    last_historical: date | None = None
    for day in dates[:-1]:
        if (latest_date - day).days > HISTORY_DAYS:
            continue

        times = _batch_times(readings_by_day[day])
        if not times:
            continue

        if live_start is not None:
            eligible = _matches_known_schedule(times, live_start)
        elif _matches_regular_day(times, _HISTORICAL_STEP):
            last_historical = day
            eligible = True
        elif _matches_regular_day(times, _LIVE_STEP):
            eligible = True
        else:
            previous_historical = (
                last_historical is not None and day - last_historical == _DAY
            )
            eligible = _matches_transition_day(
                times, previous_historical, readings_by_day.get(day + _DAY, [])
            )
        if eligible:
            complete.append(day)
    return complete


def calculate_forecast(
    readings: Iterable[Reading],
    tariff: Number = TARIFF_RATE,
    *,
    live_start: datetime | None = None,
) -> Decimal | None:
    """Estimate 30 simulated days of cost, or None if history is sparse.

    Supply all validated readings. Include eligible calendar days from the
    preceding 30 MYT days, excluding the latest day even if fully populated.
    Only complete days contribute to the average, including zero-use days.
    Pass the simulator's timezone-aware live_start when known to distinguish
    shortened historical steps from missing live batches.
    """
    if live_start is not None:
        if (
            not isinstance(live_start, datetime)
            or live_start.utcoffset() is None
        ):
            raise ValueError("live_start must be a timezone-aware datetime")
        # M1 serialises timestamps to whole seconds.
        live_start = live_start.astimezone(MALAYSIA_TIME).replace(
            microsecond=0
        )

    readings_by_day: dict[date, list[Reading]] = defaultdict(list)
    for reading in readings:
        readings_by_day[reading.timestamp.date()].append(reading)

    complete_days = _complete_days(readings_by_day, live_start)
    if len(complete_days) < MIN_FORECAST_HISTORY_DAYS:
        # Invalid tariffs must still be reported when history is sparse.
        as_nonnegative_decimal(tariff, "tariff")
        return None

    try:
        daily_totals = (
            calculate_total_energy(readings_by_day[day])
            for day in complete_days
        )
        projected_energy = (
            sum(daily_totals, Decimal(0)) * FORECAST_DAYS / len(complete_days)
        )
    except DecimalException as exc:
        raise ValueError("forecast energy cannot be represented") from exc
    return calculate_cost(projected_energy, tariff)
