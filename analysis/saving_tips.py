"""Rule-based energy-saving recommendations for a single simulated day."""

from collections.abc import Iterable
from decimal import Decimal

from .config import APPLIANCES, HIGH_USAGE_SHARE
from .energy import (
    Number,
    Reading,
    as_nonnegative_decimal,
    calculate_energy_by_appliance,
)

_APPLIANCE_TIPS = {
    "fridge": (
        "refrigerator",
        "Check the door seal and temperature settings.",
    ),
    "aircon": ("air conditioner", "Consider reducing its operating time."),
    "lights": ("lighting", "Switch off unnecessary lighting."),
    "washing_machine": ("washing machine", "Consider washing full loads."),
    "kettle": ("kettle", "Boil only the required amount of water."),
}


def generate_saving_tip(
    readings: Iterable[Reading], threshold: Number = HIGH_USAGE_SHARE
) -> str:
    """Return one recommendation for validated readings from the target day.

    The threshold is a fraction between zero and one, inclusive. Equal
    appliance totals are resolved using the configured appliance order.
    """
    high_usage_share = as_nonnegative_decimal(threshold, "threshold")
    if high_usage_share > 1:
        raise ValueError("threshold must be a fraction between 0 and 1")

    appliance_energy = calculate_energy_by_appliance(readings)
    if not appliance_energy:
        return "No energy usage data available yet."

    total_energy = sum(appliance_energy.values(), Decimal(0))
    if total_energy == 0:
        return "No electricity consumption recorded today."

    dominant_appliance = max(
        (name for name in APPLIANCES if name in appliance_energy),
        key=appliance_energy.__getitem__,
    )
    dominant_energy = appliance_energy[dominant_appliance]
    if dominant_energy < total_energy * high_usage_share:
        return "Switch off appliances when they are not needed to save energy."

    name, recommendation = _APPLIANCE_TIPS[dominant_appliance]
    percentage = dominant_energy / total_energy * 100
    return (
        f"Your {name} accounts for {percentage:.1f}% of today's energy usage. "
        f"{recommendation}"
    )
