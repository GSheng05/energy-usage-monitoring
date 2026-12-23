"""One reading sent by an appliance. The format is described in docs/interfaces.md."""

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class Reading:
    appliance: str
    timestamp: datetime
    watts: float
    energy_kwh: float

    def to_dict(self):
        """Return the reading in the shared JSON format, with the time in UTC."""
        utc_time = self.timestamp.astimezone(timezone.utc)
        return {
            "appliance": self.appliance,
            "timestamp": utc_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "watts": self.watts,
            "energy_kwh": self.energy_kwh,
        }
