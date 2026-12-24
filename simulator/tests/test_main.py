import contextlib
import io
import json
import unittest
from datetime import datetime
from unittest import mock

import main
from appliances import MALAYSIA_TIME
from tests.test_sender import FakeNodeRed

START = "2026-12-24T17:30"


class StopAfter:
    """Replaces the time module: no real waiting, and Ctrl+C is pressed after some steps."""

    def __init__(self, steps):
        self._steps_left = steps

    def monotonic(self):
        return 0

    def sleep(self, seconds):
        if self._steps_left == 0:
            raise KeyboardInterrupt
        self._steps_left -= 1


def run_main(*arguments, live_steps):
    output = io.StringIO()
    with mock.patch("simulation.time", StopAfter(live_steps)):
        with contextlib.redirect_stdout(output):
            main.main(list(arguments))
    return output.getvalue()


class ArgumentTests(unittest.TestCase):
    def test_defaults(self):
        options = main.parse_arguments([])
        today = datetime.now(MALAYSIA_TIME).date()
        self.assertEqual(options.start,
                         datetime(today.year, today.month, today.day, 17, 30, tzinfo=MALAYSIA_TIME))
        self.assertEqual((options.speed, options.past_days, options.seed), (1, 30, 0))
        self.assertFalse(options.print_only)

    def test_rejects_bad_values(self):
        for arguments in (["--speed", "0"], ["--speed", "nan"], ["--past-days", "-1"],
                          ["--start", "tomorrow"]):
            with self.subTest(arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main.parse_arguments(arguments)


class RunTests(unittest.TestCase):
    def start_server(self):
        server = FakeNodeRed()
        self.addCleanup(server.stop)
        return server

    def test_sends_past_data_then_live_until_stopped(self):
        server = self.start_server()
        output = run_main("--start", START, "--past-days", "2", "--url", server.url, live_steps=3)
        modes = [path.split("=")[1] for _, path, *_ in server.received]
        self.assertEqual(modes, ["historical"] * 3 + ["live"] * 3)
        self.assertEqual(server.received[-1][3][0]["timestamp"], "2026-12-24T09:36:00Z")
        self.assertTrue(output.endswith("Stopped.\n"))
        self.assertNotIn("Warning", output)

    def test_warns_about_rejected_and_unsent_readings(self):
        server = self.start_server()
        server.statuses = [400, 503, 503]
        output = run_main("--start", START, "--past-days", "0", "--url", server.url, live_steps=2)
        self.assertIn("Warning: 2 lists of readings were never sent.", output)
        self.assertIn("Warning: Node-RED rejected 1 lists of readings.", output)

    def test_print_only_prints_json_readings(self):
        output = run_main("--start", START, "--past-days", "0", "--print", live_steps=1)
        lines = output.splitlines()
        self.assertEqual(lines[-1], "Stopped.")
        self.assertEqual(len(lines) - 1, 71 * 5 + 5)
        self.assertEqual(json.loads(lines[-2])["appliance"], "kettle")


if __name__ == "__main__":
    unittest.main()
