"""Simulated household appliances.

Appliance                 abstract: measures energy and produces readings
|-- Fridge                cycles on and off all day
`-- ScheduledAppliance    abstract: runs in planned sessions
    |-- AirConditioner
    |-- Lights
    |-- WashingMachine
    `-- Kettle
"""

import random
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from reading import Reading

MALAYSIA_TIME = timezone(timedelta(hours=8))
ONE_MINUTE = timedelta(minutes=1)


def is_weekend(day):
    return day.weekday() >= 5  # Monday is 0, so Saturday is 5 and Sunday is 6


class Appliance(ABC):
    """Base class. A subclass only has to say how much power it uses at a given time."""

    def __init__(self, name):
        self.name = name
        self._last_read_at = None

    @abstractmethod
    def power_at(self, moment):
        """Return the power in watts at this moment."""

    def read(self, now):
        """Take a reading, including the energy used since the previous one."""
        energy_kwh = self._energy_since_last_reading(now)
        self._last_read_at = now
        return Reading(self.name, now, self.power_at(now), round(energy_kwh, 6))

    def _energy_since_last_reading(self, now):
        """Add up the energy minute by minute, so short bursts of power are not missed."""
        if self._last_read_at is None:
            return 0.0
        if now < self._last_read_at:
            raise ValueError("Readings must be taken in time order")

        energy_kwh = 0.0
        moment = self._last_read_at
        while moment < now:
            step = min(ONE_MINUTE, now - moment)
            hours = step / timedelta(hours=1)
            energy_kwh += self.power_at(moment) / 1000 * hours
            moment += step
        return energy_kwh


class Fridge(Appliance):
    """Always plugged in. The compressor runs for part of every cycle."""

    COMPRESSOR_WATTS = 150
    CYCLE_MINUTES = 45
    RUNNING_MINUTES = 15

    def __init__(self, name="fridge"):
        super().__init__(name)

    def power_at(self, moment):
        total_minutes = int(moment.timestamp() // 60)
        is_running = total_minutes % self.CYCLE_MINUTES < self.RUNNING_MINUTES
        return self.COMPRESSOR_WATTS if is_running else 0


@dataclass(frozen=True)
class Session:
    """A period when an appliance is on at a fixed power. The end time is not included."""

    start: datetime
    end: datetime
    watts: float


class ScheduledAppliance(Appliance):
    """Base class for appliances that people switch on at certain times of day."""

    def __init__(self, name, seed=0):
        super().__init__(name)
        self._seed = seed
        self._plans = {}

    @abstractmethod
    def plan_day(self, day, rng):
        """Return the list of sessions that start on this day."""

    def power_at(self, moment):
        today = moment.astimezone(MALAYSIA_TIME).date()
        yesterday = today - timedelta(days=1)  # a session can run past midnight
        for session in self._sessions_on(yesterday) + self._sessions_on(today):
            if session.start <= moment < session.end:
                return session.watts
        return 0

    def _sessions_on(self, day):
        """Plan each day once. The same seed always gives the same plan."""
        if day not in self._plans:
            rng = random.Random(f"{self._seed}-{self.name}-{day}")
            self._plans[day] = self.plan_day(day, rng)
        return self._plans[day]

    @staticmethod
    def _around(day, hour, minute, rng, vary_by):
        """Return a time on this day, up to vary_by minutes earlier or later."""
        usual_time = datetime.combine(day, time(hour, minute), MALAYSIA_TIME)
        return usual_time + timedelta(minutes=rng.randint(-vary_by, vary_by))


class AirConditioner(ScheduledAppliance):
    """On overnight, and on weekend afternoons.

    It works hard to cool the room for the first hour, then uses less to keep it cool.
    """

    COOLING_WATTS = 1300
    KEEPING_COOL_WATTS = 700

    def __init__(self, name="aircon", seed=0):
        super().__init__(name, seed)

    def plan_day(self, day, rng):
        start = self._around(day, 22, 0, rng, vary_by=30)
        sessions = self._run(start, total_minutes=rng.randint(240, 360))
        if is_weekend(day):
            start = self._around(day, 14, 0, rng, vary_by=30)
            sessions += self._run(start, total_minutes=rng.randint(120, 180))
        return sessions

    def _run(self, start, total_minutes):
        cooled = start + timedelta(minutes=60)
        end = start + timedelta(minutes=total_minutes)
        return [
            Session(start, cooled, self.COOLING_WATTS),
            Session(cooled, end, self.KEEPING_COOL_WATTS),
        ]


class Lights(ScheduledAppliance):
    """On from the evening until bedtime, which is an hour later on weekends."""

    WATTS = 80

    def __init__(self, name="lights", seed=0):
        super().__init__(name, seed)

    def plan_day(self, day, rng):
        start = self._around(day, 18, 0, rng, vary_by=15)
        end = self._around(day, 23, 0, rng, vary_by=30)
        if is_weekend(day):
            end += timedelta(hours=1)
        return [Session(start, end, self.WATTS)]


class WashingMachine(ScheduledAppliance):
    """Runs every third day, going through three stages."""

    STAGES = [("wash", 35, 500), ("rinse", 15, 150), ("spin", 10, 400)]  # name, minutes, watts

    def __init__(self, name="washing_machine", seed=0):
        super().__init__(name, seed)

    def plan_day(self, day, rng):
        if day.toordinal() % 3 != 0:
            return []
        sessions = []
        start = self._around(day, 10, 0, rng, vary_by=60)
        for _stage, minutes, watts in self.STAGES:
            end = start + timedelta(minutes=minutes)
            sessions.append(Session(start, end, watts))
            start = end
        return sessions


class Kettle(ScheduledAppliance):
    """Short bursts of high power, a few times a day. Breakfast is later on weekends."""

    WATTS = 2200
    WEEKDAY_TIMES = [(7, 30), (13, 0), (20, 30)]
    WEEKEND_TIMES = [(9, 0), (13, 0), (20, 30)]

    def __init__(self, name="kettle", seed=0):
        super().__init__(name, seed)

    def plan_day(self, day, rng):
        sessions = []
        usual_times = self.WEEKEND_TIMES if is_weekend(day) else self.WEEKDAY_TIMES
        for hour, minute in usual_times:
            start = self._around(day, hour, minute, rng, vary_by=20)
            end = start + timedelta(minutes=rng.randint(3, 5))
            sessions.append(Session(start, end, self.WATTS))
        return sessions
