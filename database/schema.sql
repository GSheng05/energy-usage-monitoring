-- timestamp is simulated time in UTC, for example 2026-12-22T12:02:00Z
CREATE TABLE IF NOT EXISTS readings (
    appliance  TEXT NOT NULL,
    timestamp  TEXT NOT NULL,
    watts      REAL NOT NULL CHECK (watts >= 0),
    energy_kwh REAL NOT NULL CHECK (energy_kwh >= 0),
    PRIMARY KEY (timestamp, appliance)
);