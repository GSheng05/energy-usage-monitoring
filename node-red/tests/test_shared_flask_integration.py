"""Exercise real simulator, SQLite, Flask and the shared dashboard flow.

Run from the repository root with the project Python and Node-RED dependencies:
    python -m unittest discover -s node-red/tests -p test_shared_flask_integration.py -v

The runtime uses disposable flows and data, free loopback ports and the real
10-second scheduler. Faults are injected only into the test Flask instance.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from http.client import HTTPConnection
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch

from flask import Response, request
from werkzeug.serving import make_server

from analysis.app import create_app
from analysis.config import APPLIANCE_COUNT, HIGH_USAGE_SHARE, MALAYSIA_TIME, TARIFF_RATE
from analysis.pipeline import AnalysisResult, analyze_readings
from analysis.tests.fixtures import RawReading, make_batch, make_history

if __package__:
    from . import test_system_integration as shared
else:
    import test_system_integration as shared


OUTPUTS = ("analysisCost", "analysisPeak", "analysisTip", "analysisForecast")
POLL_INTERVAL = 10
REQUEST_TIMEOUT = 5
DIRECT_CHECK_HEADER = "X-Analysis-Direct-Check"
WEEKEND_CHECK_TIME = datetime(2026, 12, 26, 14, 30, tzinfo=MALAYSIA_TIME)


class SharedFlaskIntegrationTests(shared.SharedSystemTestCase):
    """Verify the complete runtime while retaining the production poll interval."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._prepare_runtime()

    def setUp(self) -> None:
        self.app = create_app(self.db_path)
        self.flask_port = shared._find_free_port()
        while self.flask_port == self.port:
            self.flask_port = shared._find_free_port()
        self.poll_times: list[float] = []
        self.poll_lock = Lock()

        @self.app.before_request
        def record_poll() -> None:
            if (
                request.path == "/analysis"
                and not request.headers.get(DIRECT_CHECK_HEADER)
            ):
                with self.poll_lock:
                    self.poll_times.append(monotonic())

    @contextmanager
    def _running_flask(self) -> Iterator[None]:
        try:
            server = make_server("127.0.0.1", self.flask_port, self.app, threaded=True)
        except SystemExit as exc:
            raise RuntimeError("Could not bind the isolated Flask service") from exc
        with server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive(), "Flask service did not stop")

    def _wait_events(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        description: str,
        timeout: float = 22,
    ) -> dict[str, Any]:
        deadline = monotonic() + timeout
        events: dict[str, Any] = {}
        while monotonic() < deadline:
            events = self._events()
            if predicate(events):
                return events
            sleep(0.05)
        counts = {
            key: len(events.get(key, []))
            for key in (*OUTPUTS, "analysisRaw", "analysisStatus", "analysisDiagnostics")
        }
        self.fail(f"Timed out waiting for {description}; observer counts: {counts}")

    @staticmethod
    def _payload(events: dict[str, Any], channel: str) -> Any:
        return events[channel][-1]["payload"]

    @staticmethod
    def _formatted(result: AnalysisResult) -> tuple[str, str, str, str]:
        return (
            f"RM {result['cost']:.2f}",
            result["peakHour"],
            result["tip"],
            "N/A" if result["forecast"] is None else f"{result['forecast']:.2f}",
        )

    @staticmethod
    def _complete_poll(events: dict[str, Any]) -> bool:
        count = len(events["analysisStatus"])
        successes = sum(
            entry["payload"] == {"available": True}
            for entry in events["analysisStatus"]
        )
        return (
            count > 0
            and len(events["analysisRaw"]) == successes
            and all(len(events[key]) == count for key in OUTPUTS)
        )

    def _read_all(self) -> list[dict[str, object]]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(
                "SELECT * FROM readings ORDER BY timestamp, appliance"
            )]

    def _direct_get(self, expected: AnalysisResult) -> None:
        with closing(HTTPConnection("127.0.0.1", self.flask_port, timeout=5)) as conn:
            conn.request("GET", "/analysis", headers={DIRECT_CHECK_HEADER: "1"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), expected)

    def _expect_success(self, description: str) -> AnalysisResult:
        """Compare a fresh scheduled result, direct Flask GET and all widget inputs."""
        readings = self._read_all()
        expected = analyze_readings(readings)
        formatted = self._formatted(expected)
        before = len(self._events()["analysisStatus"])

        def matches(events: dict[str, Any]) -> bool:
            return (
                self._complete_poll(events)
                and len(events["analysisStatus"]) > before
                and self._payload(events, "analysisStatus") == {"available": True}
                and bool(events["analysisRaw"])
                and self._payload(events, "analysisRaw") == expected
                and tuple(self._payload(events, key) for key in OUTPUTS) == formatted
            )

        self._wait_events(matches, description)
        self._direct_get(expected)
        self.assertEqual(self._read_all(), readings, "Analysis must not write to SQLite")
        self._check_sql_totals(expected)
        print(f"  {description}: {expected}", flush=True)
        return expected

    def _check_sql_totals(self, expected: AnalysisResult) -> None:
        """Cross-check current day cost and peak with independent SQLite grouping."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            hourly = conn.execute(
                "SELECT strftime('%H', timestamp, '+8 hours'), SUM(energy_kwh) "
                "FROM readings WHERE date(timestamp, '+8 hours') = "
                "(SELECT date(MAX(timestamp), '+8 hours') FROM readings) "
                "GROUP BY 1 ORDER BY 1"
            ).fetchall()
            appliances = conn.execute(
                "SELECT appliance, SUM(energy_kwh) FROM readings "
                "WHERE date(timestamp, '+8 hours') = "
                "(SELECT date(MAX(timestamp), '+8 hours') FROM readings) "
                "GROUP BY appliance"
            ).fetchall()
        total = sum((Decimal(str(energy)) for _, energy in hourly), Decimal(0))
        cost = (total * TARIFF_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        self.assertEqual(expected["cost"], float(cost))
        peak = max(hourly, key=lambda row: row[1])[0] + ":00" if total else "N/A"
        self.assertEqual(expected["peakHour"], peak)
        if total:
            dominant = max(Decimal(str(energy)) for _, energy in appliances)
            share = dominant / total
            if share >= HIGH_USAGE_SHARE:
                self.assertIn(f"{share * 100:.1f}%", expected["tip"])
            else:
                self.assertEqual(
                    expected["tip"],
                    "Switch off appliances when they are not needed to save energy.",
                )

    def _check_full_history_forecast(self, result: AnalysisResult) -> None:
        """Independently check the 30 complete days in the real simulator scenario."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            days = conn.execute(
                "SELECT date(timestamp, '+8 hours'), SUM(energy_kwh) FROM readings "
                "GROUP BY 1 ORDER BY 1 DESC LIMIT 31"
            ).fetchall()
        self.assertEqual(len(days), 31)
        projected = sum((Decimal(str(energy)) for _, energy in days[1:]), Decimal(0))
        cost = (projected * TARIFF_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        self.assertEqual(result["forecast"], float(cost))

    def _expect_failure(self, event: str, before: dict[str, Any], **details: object) -> None:
        count = len(before["analysisStatus"]) + 1
        seen = self._wait_events(
            lambda ev: self._complete_poll(ev)
            and len(ev["analysisStatus"]) >= count
            and len(ev["analysisDiagnostics"]) > len(before["analysisDiagnostics"]),
            event,
        )
        self.assertEqual(len(seen["analysisStatus"]), count)
        self.assertEqual(self._payload(seen, "analysisStatus"), {"available": False})
        self.assertEqual(len(seen["analysisRaw"]), len(before["analysisRaw"]))
        self.assertEqual(len(seen["analysisDiagnostics"]), len(before["analysisDiagnostics"]) + 1)
        self.assertEqual(tuple(self._payload(seen, key) for key in OUTPUTS), ("Unavailable",) * 4)
        diagnostic = self._payload(seen, "analysisDiagnostics")
        self.assertEqual(diagnostic["event"], event)
        for key, value in details.items():
            self.assertEqual(diagnostic[key], value)
        print(f"  unavailable: {diagnostic}", flush=True)

    def _check_simulator(self) -> None:
        tz, household_factory, sender_factory, simulation, live = self._load_simulator_api()
        start = datetime(2026, 12, 25, 17, 30, tzinfo=tz)
        sender = sender_factory(url=f"http://127.0.0.1:{self.port}/readings", timeout_seconds=10)
        household = household_factory(seed=0)
        sim = simulation(household, sender, start, past_days=30)
        self.assertTrue(sim.send_past_data())
        self.assertEqual(self._wait_db_count(14755, 15), 14755)
        events = self._events()
        for channel in ("gauge", "chart", "alertHousehold", "alertAircon", "alertLights"):
            self.assertFalse(events[channel], f"Historical preload leaked into {channel}")
        weekday = self._expect_success("Friday historical preload (14,755 rows)")
        self._check_full_history_forecast(weekday)

        first_time = start + simulation.LIVE_STEP
        first_batch = household.read_all(first_time)
        self.assertTrue(sender.send(first_batch, live))
        self.assertEqual(self._wait_db_count(14760), 14760)
        self._wait_events(lambda ev: len(ev["gauge"]) >= 1, "first live gauge")
        first = self._expect_success("First live batch (14,760 rows)")
        self.assertGreaterEqual(first["cost"], weekday["cost"])
        self.assertEqual(first["forecast"], weekday["forecast"])

        self.assertTrue(sender.send(first_batch, live))
        replay = self._expect_success("Duplicate live batch")
        self.assertEqual(self._db_count(), 14760)
        self.assertEqual(replay, first)

        # Resume the real simulator from its last reading, skipping real-time waits.
        midnight = (start + timedelta(days=1)).replace(hour=0, minute=0)
        last_friday = midnight - simulation.LIVE_STEP
        steps = int((last_friday - first_time) / simulation.LIVE_STEP)
        simulation(household, sender, first_time, past_days=0).run_live(
            minutes_per_second=600, max_steps=steps
        )
        expected_rows = 14760 + steps * APPLIANCE_COUNT
        self.assertEqual(self._wait_db_count(expected_rows, 15), expected_rows)
        end_friday = self._expect_success("Friday 23:58 before rollover")
        self.assertEqual(end_friday["forecast"], weekday["forecast"])

        simulation(household, sender, last_friday, past_days=0).run_live(
            minutes_per_second=600, max_steps=1
        )
        expected_rows += APPLIANCE_COUNT
        self.assertEqual(self._wait_db_count(expected_rows), expected_rows)
        saturday = self._expect_success("Saturday 00:00 after rollover")
        self.assertLess(saturday["cost"], end_friday["cost"])
        self._check_full_history_forecast(saturday)

        # Include weekend-specific afternoon air conditioning, not only midnight.
        steps = int((WEEKEND_CHECK_TIME - midnight) / simulation.LIVE_STEP)
        simulation(household, sender, midnight, past_days=0).run_live(
            minutes_per_second=600, max_steps=steps
        )
        expected_rows += steps * APPLIANCE_COUNT
        self.assertEqual(self._wait_db_count(expected_rows, 15), expected_rows)
        weekend = self._expect_success("Saturday 14:30 live readings")
        self.assertGreaterEqual(weekend["cost"], saturday["cost"])
        self.assertEqual(weekend["forecast"], saturday["forecast"])
        self.assertEqual(sender.rejected_count, 0)
        self.assertEqual(sender.waiting_count, 0)

    def _replace_readings(self, rows: list[RawReading]) -> None:
        """Install deterministic edge cases only in the isolated test database."""
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("DELETE FROM readings")
            conn.executemany(
                "INSERT INTO readings (appliance, timestamp, watts, energy_kwh) "
                "VALUES (:appliance, :timestamp, :watts, :energy_kwh)", rows,
            )

    def _check_edge_cases(self) -> None:
        day = datetime(2026, 12, 26, tzinfo=MALAYSIA_TIME)
        self._replace_readings(make_batch(day, 2))
        sparse = self._expect_success("Insufficient historical data")
        self.assertEqual(sparse["cost"], 1.0)
        self.assertIsNone(sparse["forecast"])
        self._replace_readings([])
        empty = self._expect_success("Empty table")
        self.assertEqual(empty["cost"], 0.0)
        self.assertIsNone(empty["forecast"])
        self._replace_readings(make_history(day.date(), 7, 0) + make_batch(day))
        zero = self._expect_success("Complete history with zero usage")
        self.assertEqual(zero["cost"], 0.0)
        self.assertEqual(zero["forecast"], 0.0)

    def _check_errors(self) -> None:
        before = self._events()
        # SQLite remains open in Node-RED. An exclusive lock exercises a real
        # loader failure without renaming or removing its open database file.
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("BEGIN EXCLUSIVE")
            try:
                with self.assertLogs(self.app.logger, level="WARNING"):
                    self._expect_failure("analysis_http_error", before, statusCode=503)
            finally:
                conn.rollback()
        before = self._events()
        with (
            patch("analysis.app.analyze_readings", side_effect=RuntimeError("test failure")),
            self.assertLogs(self.app.logger, level="ERROR"),
        ):
            self._expect_failure("analysis_http_error", before, statusCode=500)
        before = self._events()
        with patch.dict(
            self.app.view_functions,
            get_analysis=lambda: Response("invalid JSON", mimetype="application/json"),
        ):
            self._expect_failure("analysis_invalid_response", before)

        entered, release, finished = Event(), Event(), Event()
        real_view = self.app.view_functions["get_analysis"]

        def slow_view() -> Any:
            entered.set()
            try:
                release.wait(timeout=REQUEST_TIMEOUT + 3)
                return real_view()
            finally:
                finished.set()

        before = self._events()
        with patch.dict(self.app.view_functions, get_analysis=slow_view):
            try:
                self.assertTrue(entered.wait(timeout=POLL_INTERVAL + 3))
                with self.poll_lock:
                    start = self.poll_times[-1]
                    count = len(self.poll_times)
                status, _ = self._http("POST", "/__sys/poll")
                self.assertEqual(status, 202)
                self._expect_failure("analysis_request_error", before, reason="timeout")
                self.assertAlmostEqual(monotonic() - start, REQUEST_TIMEOUT, delta=1.5)
                with self.poll_lock:
                    self.assertEqual(len(self.poll_times), count)
            finally:
                release.set()
                if entered.is_set():
                    self.assertTrue(finished.wait(timeout=5))

    def test_real_system_analysis_and_recovery(self) -> None:
        """Run one scheduler across the full data, failure and recovery sequence."""
        with self._running_flask():
            self._start_runtime(
                f"http://127.0.0.1:{self.flask_port}/analysis", scheduled=True
            )
            status, html = self._http("GET", "/dashboard/energy")
            self.assertEqual(status, 200)
            self.assertIn("html", html.lower())
            self._expect_success("Startup with empty database")
            self._check_simulator()
            self._check_edge_cases()
            self._check_errors()

        before = self._events()
        self._expect_failure("analysis_request_error", before, reason="connection_refused")
        previous_rows = self._db_count()
        # A quiet live batch clears any previously active alert before the
        # threshold-crossing batch. Both occur after the last simulated time.
        self._post_live("2026-12-26T06:32:00Z")
        previous_alerts = len(self._events()["alertHousehold"])
        live = self._post_live("2026-12-26T06:34:00Z", fridge=150, kettle=2200)
        expected_rows = previous_rows + 2 * APPLIANCE_COUNT
        self.assertEqual(self._wait_db_count(expected_rows), expected_rows)
        self.assertEqual(self._payload(live, "gauge"), 2350)
        self.assertGreater(len(live["alertHousehold"]), previous_alerts)
        with self._running_flask():
            self._expect_success("Automatic recovery with readings received during outage")

        with self.poll_lock:
            intervals = [b - a for a, b in zip(self.poll_times, self.poll_times[1:])]
        # The refused connection is not recorded by Flask, so one interval
        # includes an extra scheduler tick. All others retain the 10-second cadence.
        self.assertGreater(len(intervals), 2, "Insufficient scheduled polls")
        outage_gaps = 0
        for interval in intervals:
            if abs(interval - 2 * POLL_INTERVAL) < 1.5:
                outage_gaps += 1
            else:
                self.assertAlmostEqual(interval, POLL_INTERVAL, delta=1.5)
        self.assertEqual(outage_gaps, 1, "Expected one refused scheduler tick")
        print("  Scheduled intervals:", ", ".join(f"{v:.3f}s" for v in intervals), flush=True)
