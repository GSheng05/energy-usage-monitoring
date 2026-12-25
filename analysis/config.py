"""Shared simulator settings and configurable analysis defaults."""

from datetime import timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Final

# Confirmed simulator interface.
MALAYSIA_TIME: Final[timezone] = timezone(timedelta(hours=8))
LIVE_INTERVAL_MINUTES: Final[int] = 2
HISTORICAL_INTERVAL_MINUTES: Final[int] = 15
HISTORY_DAYS: Final[int] = 30
APPLIANCES: Final[tuple[str, ...]] = (
    "fridge", "aircon", "lights", "washing_machine", "kettle"
)
APPLIANCE_COUNT: Final[int] = len(APPLIANCES)

# M4's shared database; independent of the current working directory.
DATABASE_PATH: Final[Path] = (
    Path(__file__).resolve().parents[1] / "node-red" / "readings.db"
)

# Proposed demonstration settings. Keep these separate from the simulator.
TARIFF_RATE: Final[Decimal] = Decimal("0.50")  # Illustrative RM/kWh
FORECAST_DAYS: Final[int] = 30
MIN_FORECAST_HISTORY_DAYS: Final[int] = 7
HIGH_USAGE_SHARE: Final[Decimal] = Decimal("0.50")  # Share of total kWh
