"""Verify the standalone analysis polling tab against the real Flask analysis service.

Run from the repository root with Node-RED dependencies installed:
    python -m unittest discover -s node-red/tests -p test_flask_integration.py -v

Port 5000 must be free. Only temporary flows and SQLite data are used.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, time
from http.client import HTTPConnection
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch

from flask import Response, request
from werkzeug.serving import make_server

from analysis.app import create_app
from analysis.config import MALAYSIA_TIME
from analysis.pipeline import AnalysisResult, analyze_readings
from analysis.tests.database_fixtures import ReadingsDatabaseTestCase
from analysis.tests.fixtures import (
    RawReading,
    make_batch,
    make_default_preload,
    make_history,
    make_reading,
)

# unittest imports by package for a file path and by module for discovery.
if __package__:
    from . import test_analysis_polling as polling
else:
    import test_analysis_polling as polling

HOST = "127.0.0.1"
FLASK_PORT = 5000
POLL_INTERVAL = 10
REQUEST_TIMEOUT = 5
TEST_DAY = date(2026, 12, 25)


def standalone_flows() -> list[dict[str, Any]]:
    """Attach the existing polling test receivers and Debug nodes to a flow copy."""
    nodes = json.loads(polling.ANALYSIS_POLLING_FLOW_PATH.read_text(encoding="utf-8"))
    by_id = {node["id"]: node for node in nodes}
    analysis_out = by_id["analysis_out"]
    status_out = by_id["analysis_status_out"]
    for node in nodes:
        for targets in node.get("wires", []):
            if "analysis_diag_debug" in targets:
                targets.append("analysis_test_diag_cap")
    receivers = polling._build_polling_test_harness(
        analysis_out_id=analysis_out["id"],
        status_out_id=status_out["id"],
        prepare_node_id="analysis_prepare",
    )
    inputs = [node for node in receivers if node["type"] == "link in"]
    for node in inputs:
        # Derive reciprocal links from the harness to avoid duplicating receiver IDs.
        for source_id in node["links"]:
            by_id[source_id]["links"].append(node["id"])
        debug_id = node["id"] + "_debug"
        node["wires"][0].append(debug_id)
        receivers.append(
            {
                **by_id["analysis_diag_debug"],
                "id": debug_id,
                "z": node["z"],
                "name": node["name"],
                "x": 670,
                "y": node["y"],
                "wires": [],
            }
        )
    return nodes + receivers


class StandalonePollingRuntime(polling._IsolatedNodeRedRuntime):
    """Reuse the isolated Node-RED runtime with short readiness probes before polling starts."""

    def _wait_ready(self, timeout_s: float) -> None:
        # The HTTP listener can open before flows are ready. A long probe can
        # miss the initial polling interval while waiting for that first reply.
        deadline = monotonic() + timeout_s
        last_error = "process exited before first probe"
        try:
            while monotonic() < deadline and self.process.poll() is None:
                try:
                    with closing(
                        HTTPConnection(HOST, self.port, timeout=0.5)
                    ) as conn:
                        conn.request("GET", "/__test/events")
                        response = conn.getresponse()
                        response.read()
                        if response.status == 200:
                            return
                        last_error = f"HTTP {response.status}"
                except OSError as exc:
                    last_error = str(exc)
                sleep(0.1)
            logs = self.log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"Node-RED startup failed ({last_error}). Logs:\n{logs}")
        except BaseException:
            self.stop()
            raise


class FlaskPollingIntegrationTests(ReadingsDatabaseTestCase):
    """Exercise actual HTTP polling, availability, timing and recovery."""

    def setUp(self) -> None:
        super().setUp()
        self.assertTrue(
            polling.NODE_RED_ENTRY.is_file(),
            "Install Node-RED dependencies with npm --prefix node-red install.",
        )
        self.app = create_app(self.database_path)
        self._request_times: list[float] = []
        self._request_lock = Lock()
        self._first_poll = Event()
        self._counts = {"status": 0, "analysis": 0, "diagnostics": 0}

        @self.app.before_request
        def record_poll() -> None:
            if request.path == "/analysis" and not request.headers.get("X-Analysis-Direct-Check"):
                with self._request_lock:
                    self._request_times.append(monotonic())
                self._first_poll.set()

    @contextmanager
    def _running_flask(self) -> Iterator[None]:
        try:
            server = make_server(HOST, FLASK_PORT, self.app, threaded=True)
        except SystemExit as exc:
            raise RuntimeError(f"Cannot start Flask on {HOST}:{FLASK_PORT}.") from exc
        with server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive(), "Flask failed to stop")

    def _poll_times(self) -> list[float]:
        with self._request_lock:
            return self._request_times.copy()

    def _next_output(self, *, available: bool) -> dict[str, Any]:
        """Require one status and exactly one result or diagnostic per poll."""
        channel = "analysis" if available else "diagnostics"
        self._counts["status"] += 1
        self._counts[channel] += 1
        deadline = monotonic() + POLL_INTERVAL + REQUEST_TIMEOUT + 2
        while True:
            status, body = self.runtime.http_request("GET", "/__test/events")
            self.assertEqual(status, 200, body)
            events = json.loads(body)
            counts = {key: len(events[key]) for key in self._counts}
            for key, count in counts.items():
                self.assertLessEqual(
                    count, self._counts[key], f"Unexpected {key} event"
                )
            if counts == self._counts:
                availability = events["status"][-1]["payload"]
                self.assertEqual(set(availability), {"available"})
                self.assertIs(availability["available"], available)
                return events[channel][-1]["payload"]
            if monotonic() >= deadline:
                self.fail(
                    f"Expected {self._counts}, received {counts}. Events: {events}"
                )
            sleep(0.05)

    def _check_direct_get(self, expected: AnalysisResult) -> None:
        start = monotonic()
        with closing(HTTPConnection(HOST, FLASK_PORT, timeout=REQUEST_TIMEOUT)) as conn:
            conn.request("GET", "/analysis", headers={"X-Analysis-Direct-Check": "1"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), expected)
        elapsed = monotonic() - start
        self.assertLess(elapsed, REQUEST_TIMEOUT)
        print(f"  HTTP 200: {expected}; direct GET {elapsed:.3f}s", flush=True)

    def _expect_success(self, expected: AnalysisResult) -> None:
        payload = self._next_output(available=True)
        self.assertEqual(set(payload), {"cost", "peakHour", "tip", "forecast"})
        self.assertEqual(payload, expected)
        # JSON false and 0 compare equal in Python. Check money types explicitly.
        self.assertIn(type(payload["cost"]), (int, float))
        if payload["forecast"] is not None:
            self.assertIn(type(payload["forecast"]), (int, float))
        self._check_direct_get(expected)

    def _expect_failure(self, event: str, **details: object) -> None:
        diagnostic = self._next_output(available=False)
        self.assertEqual(diagnostic["event"], event)
        for key, value in details.items():
            self.assertEqual(diagnostic[key], value)
        print(f"  unavailable; no analysis result: {diagnostic}", flush=True)

    def _check_preload(self, readings: list[RawReading]) -> None:
        self.assertTrue(self._first_poll.wait(timeout=4), "Missing startup poll")
        expected = analyze_readings(readings)
        for _ in range(3):
            self._expect_success(expected)
        times = self._poll_times()
        self.assertEqual(len(times), 3)
        for earlier, later in zip(times, times[1:]):
            interval = later - earlier
            self.assertAlmostEqual(interval, POLL_INTERVAL, delta=1.5)
            print(f"  scheduled interval {interval:.3f}s", flush=True)

    def _check_dataset(self, readings: list[RawReading]) -> AnalysisResult:
        with closing(sqlite3.connect(self.database_path)) as conn, conn:
            conn.execute("DELETE FROM readings")
        self.insert_readings(readings)
        expected = analyze_readings(readings)
        self._expect_success(expected)
        return expected

    def _check_error_responses(self) -> None:
        saved = self.database_path.with_name("saved.db")
        self.database_path.rename(saved)
        try:
            with self.assertLogs(self.app.logger, level="WARNING"):
                self._expect_failure("analysis_http_error", statusCode=503)
            self.assertFalse(self.database_path.exists())
        finally:
            saved.rename(self.database_path)

        with (
            patch("analysis.app.analyze_readings", side_effect=RuntimeError("test")),
            self.assertLogs(self.app.logger, level="ERROR"),
        ):
            self._expect_failure("analysis_http_error", statusCode=500)

        def malformed_response() -> Response:
            return Response("invalid JSON", mimetype="application/json")

        with patch.dict(self.app.view_functions, get_analysis=malformed_response):
            self._expect_failure("analysis_invalid_response")

    def _check_timeout_and_overlap(self) -> None:
        entered = Event()
        release = Event()
        finished = Event()
        real_view = self.app.view_functions["get_analysis"]

        def slow_response() -> Any:
            entered.set()
            try:
                release.wait(timeout=REQUEST_TIMEOUT + 3)
                return real_view()
            finally:
                finished.set()

        count = len(self._poll_times())
        with patch.dict(self.app.view_functions, get_analysis=slow_response):
            try:
                self.assertTrue(
                    entered.wait(timeout=POLL_INTERVAL + 3), "Scheduled request missing"
                )
                started = self._poll_times()[-1]
                status, body = self.runtime.http_request("POST", "/__test/trigger-poll")
                self.assertEqual(status, 202, body)
                self._expect_failure("analysis_request_error", reason="timeout")
                elapsed = monotonic() - started
                self.assertGreaterEqual(elapsed, REQUEST_TIMEOUT - 0.8)
                self.assertLessEqual(elapsed, REQUEST_TIMEOUT + 1.8)
                self.assertEqual(len(self._poll_times()), count + 1)
                print(
                    f"  timeout {elapsed:.3f}s; overlapping trigger skipped",
                    flush=True,
                )
            finally:
                release.set()
                if entered.is_set():
                    self.assertTrue(finished.wait(timeout=5))

    def test_real_flask_polling_and_recovery(self) -> None:
        """Keep one Node-RED scheduler running across the Flask outage."""
        readings = make_default_preload(TEST_DAY)
        self.insert_readings(readings)
        before = self.stored_readings()

        with self._running_flask():
            self.runtime = StandalonePollingRuntime(
                standalone_flows(), prefix="flask-polling-integration-"
            )
            self.addCleanup(self.runtime.stop)
            self._check_preload(readings)
            self.assertEqual(self.stored_readings(), before)
            self._check_dataset([make_reading(energy_kwh=2)])
            self._check_dataset([])
            midnight = datetime.combine(TEST_DAY, time.min, tzinfo=MALAYSIA_TIME)
            zero_usage = make_history(TEST_DAY, 7, 0) + make_batch(midnight)
            recovery_result = self._check_dataset(zero_usage)
            self._check_error_responses()
            self._check_timeout_and_overlap()

        self._expect_failure("analysis_request_error", reason="connection_refused")
        with self._running_flask():
            self._expect_success(recovery_result)
