"""Runs a household through simulated time and sends its readings."""

import time
from datetime import timedelta

from appliances import MALAYSIA_TIME
from sender import HISTORICAL, LIVE


class Simulation:
    PAST_STEP = timedelta(minutes=15)
    LIVE_STEP = timedelta(minutes=2)

    def __init__(self, household, sender, live_start, past_days=30):
        if live_start.tzinfo is None:
            raise ValueError("live_start needs a time zone")
        if past_days < 0:
            raise ValueError("past_days cannot be negative")
        self._household = household
        self._sender = sender
        self._live_start = live_start.astimezone(MALAYSIA_TIME)
        midnight = self._live_start.replace(hour=0, minute=0, second=0, microsecond=0)
        self._past_start = midnight - timedelta(days=past_days)

    def send_past_data(self):
        """Send the full past days, then the current day up to live_start, one list per day.

        Return True if everything was delivered.
        """
        day_readings = []
        now = self._past_start
        while True:
            day_readings += self._household.read_all(now)
            if now == self._live_start:
                break
            # The last step can be shorter, so that the past data ends exactly at live_start.
            next_time = min(now + self.PAST_STEP, self._live_start)
            if next_time.date() != now.date():
                self._sender.send(day_readings, HISTORICAL)
                day_readings = []
            now = next_time
        # The sender keeps any list it could not deliver, so the last result covers all of them.
        return self._sender.send(day_readings, HISTORICAL)

    def run_live(self, minutes_per_second=1, max_steps=None):
        """Carry on from live_start, sending one list per step until stopped.

        minutes_per_second is how many simulated minutes pass in one real second.
        """
        if minutes_per_second <= 0:
            raise ValueError("minutes_per_second must be more than 0")
        seconds_per_step = self.LIVE_STEP / timedelta(minutes=1) / minutes_per_second
        started_at = time.monotonic()
        step = 0
        while max_steps is None or step < max_steps:
            step += 1
            # Each step has a fixed due time, so slow sends do not add up to a delay.
            due_at = started_at + step * seconds_per_step
            time.sleep(max(0, due_at - time.monotonic()))
            now = self._live_start + step * self.LIVE_STEP
            self._sender.send(self._household.read_all(now), LIVE)
