"""Pure, flat-rate electricity cost calculations in Malaysian ringgit."""

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, DecimalException
from typing import TypeAlias, TypeVar

from .config import TARIFF_RATE
from .energy import (
    Reading,
    as_nonnegative_decimal,
    calculate_daily_energy,
    calculate_total_energy,
    filter_by_date,
)

_SEN = Decimal("0.01")
_Key = TypeVar("_Key", str, date)
Number: TypeAlias = int | float | Decimal


def _cost_at_rate(energy_kwh: Number, rate: Decimal) -> Decimal:
    """Price one energy total using an already validated tariff."""
    energy = as_nonnegative_decimal(energy_kwh, "energy_kwh")
    try:
        amount = (energy * rate).quantize(_SEN, rounding=ROUND_HALF_UP)
    except DecimalException as exc:
        raise ValueError(
            "cost cannot be represented to the nearest sen"
        ) from exc
    return amount.copy_abs() if amount.is_zero() else amount


def _group_costs(
    totals: Mapping[_Key, Number], tariff: Number
) -> dict[_Key, Decimal]:
    """Apply a single tariff to all energy totals, preserving their keys."""
    rate = as_nonnegative_decimal(tariff, "tariff")
    costs = {}
    for key, energy in totals.items():
        try:
            costs[key] = _cost_at_rate(energy, rate)
        except ValueError as exc:
            raise ValueError(f"invalid cost for {key}: {exc}") from exc
    return costs


def calculate_cost(
    energy_kwh: Number, tariff: Number = TARIFF_RATE
) -> Decimal:
    """Multiply energy by a flat RM/kWh tariff and round to the nearest sen."""
    return _cost_at_rate(energy_kwh, as_nonnegative_decimal(tariff, "tariff"))


def calculate_daily_cost(
    readings: Iterable[Reading],
    target_date: date,
    tariff: Number = TARIFF_RATE,
) -> Decimal:
    """Calculate the total cost of readings assigned to a local day."""
    daily_readings = filter_by_date(readings, target_date)
    return calculate_cost(calculate_total_energy(daily_readings), tariff)


def calculate_appliance_costs(
    appliance_energy: Mapping[str, Number], tariff: Number = TARIFF_RATE
) -> dict[str, Decimal]:
    """Calculate rounded individual costs from energy totals per appliance."""
    return _group_costs(appliance_energy, tariff)


def calculate_daily_costs(
    readings: Iterable[Reading], tariff: Number = TARIFF_RATE
) -> dict[date, Decimal]:
    """Calculate the cost for every local date represented in the readings."""
    return _group_costs(calculate_daily_energy(readings), tariff)
