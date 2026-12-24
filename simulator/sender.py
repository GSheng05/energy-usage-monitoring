"""Ways to send readings.

Sender                abstract: anything that readings can be sent to
|-- ConsoleSender     prints them to the screen
|-- NodeRedSender     posts them to Node-RED over HTTP
`-- ProgressSender    prints a short summary, then passes them to another sender
"""

import json
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from http.client import HTTPException

from appliances import MALAYSIA_TIME

# Every list is sent with one of these, so that Node-RED knows how to treat it.
HISTORICAL = "historical"
LIVE = "live"


class Sender(ABC):
    @abstractmethod
    def send(self, readings, mode):
        """Send a list of readings. Return True if nothing is left waiting to be sent."""


class ConsoleSender(Sender):
    def send(self, readings, mode):
        for reading in readings:
            print(json.dumps(reading.to_dict()))
        return True


class NodeRedSender(Sender):
    """Posts each list of readings to Node-RED.

    If Node-RED is not available, the lists are kept and sent again, oldest first, the next time
    send() is called. Sending a list twice is safe because the database ignores duplicates.
    """

    # 127.0.0.1 is this computer. On Windows, "localhost" can add a delay to every request.
    DEFAULT_URL = "http://127.0.0.1:1880/readings"

    def __init__(self, url=DEFAULT_URL, timeout_seconds=5):
        self._url = url
        self._timeout_seconds = timeout_seconds
        self._waiting = deque()
        self._is_offline = False
        self.rejected_count = 0

    @property
    def waiting_count(self):
        """How many lists are still waiting to be sent."""
        return len(self._waiting)

    def send(self, readings, mode):
        self._waiting.append(([reading.to_dict() for reading in readings], mode))
        while self._waiting:
            try:
                self._post(*self._waiting[0])
            except urllib.error.HTTPError as error:
                reply = error.read(300).decode("utf-8", "replace")
                error.close()
                if error.code != 400:
                    # For example, 404 while Node-RED is still starting its flows.
                    self._report_offline(f"HTTP {error.code}")
                    return False
                # The data itself is wrong, so sending it again would never work.
                print(f"Node-RED rejected a list of readings, so it was not saved: {reply}")
                self.rejected_count += 1
            except (OSError, HTTPException) as error:
                self._report_offline(error)
                return False
            self._waiting.popleft()

        if self._is_offline:
            print("Node-RED is available again. All waiting readings were sent.")
            self._is_offline = False
        return True

    def _post(self, readings, mode):
        request = urllib.request.Request(
            f"{self._url}?mode={mode}",
            data=json.dumps(readings).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
            response.read()

    def _report_offline(self, reason):
        """Say it once, not on every failed attempt."""
        if not self._is_offline:
            print(f"Node-RED is not available ({reason}). Readings are being kept to send later.")
            self._is_offline = True


class ProgressSender(Sender):
    """Wraps another sender and prints one line for each list, to show what is happening."""

    def __init__(self, sender):
        self._sender = sender

    def send(self, readings, mode):
        time = readings[-1].timestamp.astimezone(MALAYSIA_TIME)
        if mode == LIVE:
            total = sum(reading.watts for reading in readings)
            running = [f"{r.appliance} {r.watts:g} W" for r in readings if r.watts > 0]
            print(f"{time:%d %b %H:%M}  total {total:g} W  ({', '.join(running) or 'all off'})")
        else:
            print(f"{time:%d %b}  {len(readings)} past readings")
        return self._sender.send(readings, mode)
