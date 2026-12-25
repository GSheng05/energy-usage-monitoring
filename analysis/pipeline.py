"""Compose the pure analysis functions into a dashboard-ready result."""

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import TypedDict

from .config import TARIFF_RATE
from .cost import calculate_cost
from .energy import (
    Number,
    calculate_total_energy,
    filter_by_date,
    get_latest_date,
    validate_readings,
)
from .forecast import calculate_forecast
from .peak_hours import identify_peak_hour
from .saving_tips import generate_saving_tip


class AnalysisResult(TypedDict):
    """Four JSON-compatible fields agreed with the dashboard module."""

    cost: float
    peakHour: str
    tip: str
    forecast: float | None


def analyze_readings(
    raw_readings: Iterable[Mapping[str, object]],
    tariff: Number = TARIFF_RATE,
    *,
    live_start: datetime | None = None,
) -> AnalysisResult:
    """Calculate today's cost, peak and tip, plus a 30-day cost forecast.

    Readings are validated once. Today's date comes from the latest
    Malaysia-time timestamp, and history is passed to the forecast in full.
    Supply the simulator's timezone-aware live_start when known.
    Invalid readings or settings raise an error. Insufficient complete
    history returns a null forecast, while empty input returns a zero cost.
    """
    readings = validate_readings(raw_readings)
    latest_date = get_latest_date(readings)
    today = (
        filter_by_date(readings, latest_date)
        if latest_date is not None
        else ()
    )

    cost = calculate_cost(calculate_total_energy(today), tariff)
    forecast = calculate_forecast(readings, tariff, live_start=live_start)

    # Keep Decimal calculations in the core until JSON output.
    return {
        "cost": float(cost),
        "peakHour": identify_peak_hour(today),
        "tip": generate_saving_tip(today),
        "forecast": float(forecast) if forecast is not None else None,
    }
