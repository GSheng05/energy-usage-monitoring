"""Runs a household through simulated time and sends its readings."""

from datetime import timedelta

from appliances import MALAYSIA_TIME


class Simulation:
    PAST_STEP = timedelta(minutes=15)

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
                self._sender.send(day_readings)
                day_readings = []
            now = next_time
        # The sender keeps any list it could not deliver, so the last result covers all of them.
        return self._sender.send(day_readings)
