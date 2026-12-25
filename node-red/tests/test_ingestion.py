"""Automated integration tests for Node-RED HTTP ingestion and input validation.

Runs the real Node-RED flow exported in ``node-red/flows/ingestion.json`` inside an
isolated temporary Node-RED runtime bound to 127.0.0.1 with an ephemeral port,
plus a test-only Link In receiver attached in the temporary copy to verify
downstream messages emitted from ``Validated readings out``.

Run from repository root:
    python -m unittest discover -s node-red/tests -v
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any


NODE_RED_DIR = Path(__file__).resolve().parents[1]
INGESTION_FLOW_PATH = NODE_RED_DIR / "flows" / "ingestion.json"
NODE_MODULES_DIR = NODE_RED_DIR / "node_modules"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _live_batch(timestamp: str = "2026-12-22T12:02:00Z") -> list[dict[str, Any]]:
    return [
        {"appliance": "fridge", "timestamp": timestamp, "watts": 150, "energy_kwh": 0.005},
        {"appliance": "aircon", "timestamp": timestamp, "watts": 1300, "energy_kwh": 0.043},
        {"appliance": "lights", "timestamp": timestamp, "watts": 80, "energy_kwh": 0.003},
        {"appliance": "washing_machine", "timestamp": timestamp, "watts": 0, "energy_kwh": 0},
        {"appliance": "kettle", "timestamp": timestamp, "watts": 2200, "energy_kwh": 0.073},
    ]


def _single_reading(
    appliance: str = "aircon",
    timestamp: str = "2026-12-22T12:02:00Z",
    watts: Any = 1300,
    energy_kwh: Any = 0.043,
) -> dict[str, Any]:
    return {
        "appliance": appliance,
        "timestamp": timestamp,
        "watts": watts,
        "energy_kwh": energy_kwh,
    }


def _build_test_harness_nodes(validated_out_id: str) -> list[dict[str, Any]]:
    """Build test-only receiver nodes appended solely inside the temporary runtime."""
    tab_id = "ingestion_test_harness_tab"
    link_in_id = "ingestion_test_rx_link_in"
    capture_fn_id = "ingestion_test_rx_capture"
    get_in_id = "ingestion_test_get_events_in"
    get_fn_id = "ingestion_test_get_events_fn"
    get_res_id = "ingestion_test_get_events_res"
    reset_in_id = "ingestion_test_reset_in"
    reset_fn_id = "ingestion_test_reset_fn"
    reset_res_id = "ingestion_test_reset_res"

    capture_code = "\n".join([
        "const events = flow.get('capturedEvents') || [];",
        "const keys = Object.keys(msg);",
        "events.push({",
        "    keys: keys,",
        "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
        "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
        "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
        "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
        "    payload: msg.payload,",
        "    mode: msg.mode,",
        "    readingCount: msg.readingCount",
        "});",
        "flow.set('capturedEvents', events);",
        "return null;",
    ])

    get_code = "\n".join([
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = flow.get('capturedEvents') || [];",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('capturedEvents', []);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    return [
        {
            "id": tab_id,
            "type": "tab",
            "label": "Test Harness Receiver",
            "disabled": False,
            "info": "Temporary test-only receiver excluded from production export.",
        },
        {
            "id": link_in_id,
            "type": "link in",
            "z": tab_id,
            "name": "Test capture in",
            "links": [validated_out_id],
            "x": 140,
            "y": 100,
            "wires": [[capture_fn_id]],
        },
        {
            "id": capture_fn_id,
            "type": "function",
            "z": tab_id,
            "name": "Capture downstream event",
            "func": capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 100,
            "wires": [[]],
        },
        {
            "id": get_in_id,
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 180,
            "wires": [[get_fn_id]],
        },
        {
            "id": get_fn_id,
            "type": "function",
            "z": tab_id,
            "name": "Read captured events",
            "func": get_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 180,
            "wires": [[get_res_id]],
        },
        {
            "id": get_res_id,
            "type": "http response",
            "z": tab_id,
            "name": "Send captured events",
            "statusCode": "200",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 610,
            "y": 180,
            "wires": [],
        },
        {
            "id": reset_in_id,
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 260,
            "wires": [[reset_fn_id]],
        },
        {
            "id": reset_fn_id,
            "type": "function",
            "z": tab_id,
            "name": "Reset captured events",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 260,
            "wires": [[reset_res_id]],
        },
        {
            "id": reset_res_id,
            "type": "http response",
            "z": tab_id,
            "name": "Send reset response",
            "statusCode": "200",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 610,
            "y": 260,
            "wires": [],
        },
    ]


class IngestionFlowTests(unittest.TestCase):
    """End-to-end tests against Node-RED running node-red/flows/ingestion.json."""

    temp_dir: Path
    junction_path: Path
    port: int
    process: subprocess.Popen[str]
    log_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        if not INGESTION_FLOW_PATH.is_file():
            raise FileNotFoundError(f"Missing ingestion flow: {INGESTION_FLOW_PATH}")
        if not NODE_MODULES_DIR.is_dir():
            raise FileNotFoundError(f"Missing node_modules directory: {NODE_MODULES_DIR}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="ingestion-test-"))
        cls.junction_path = cls.temp_dir / "node_modules"
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        # Prepare isolated runtime directory without touching shared flows.json
        for filename in ("package.json", "package-lock.json"):
            shutil.copy2(NODE_RED_DIR / filename, cls.temp_dir / filename)

        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(cls.junction_path), str(NODE_MODULES_DIR)],
                check=True,
                capture_output=True,
                text=True,
            )
        else:
            os.symlink(NODE_MODULES_DIR, cls.junction_path)

        exported_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        validated_out_nodes = [
            n
            for n in exported_nodes
            if n.get("type") == "link out" and n.get("name") == "Validated readings out"
        ]
        if len(validated_out_nodes) != 1:
            raise AssertionError(
                f"Expected exactly one 'Validated readings out' link out node, found {len(validated_out_nodes)}"
            )
        validated_out = validated_out_nodes[0]
        validated_out["links"] = list(validated_out.get("links") or []) + ["ingestion_test_rx_link_in"]

        combined_flows = exported_nodes + _build_test_harness_nodes(validated_out["id"])
        (cls.temp_dir / "flows.json").write_text(
            json.dumps(combined_flows, indent=4), encoding="utf-8"
        )
        (cls.temp_dir / "settings.js").write_text(
            (
                "module.exports = {\n"
                '    uiHost: "127.0.0.1",\n'
                f"    uiPort: {cls.port},\n"
                '    flowFile: "flows.json",\n'
                "    logging: { console: { level: 'info', metrics: false, audit: false } }\n"
                "};\n"
            ),
            encoding="utf-8",
        )

        node_red_bin = (
            NODE_MODULES_DIR / ".bin" / ("node-red.cmd" if os.name == "nt" else "node-red")
        )
        cls._log_file = cls.log_path.open("w", encoding="utf-8")
        cmd = (
            ["cmd", "/c", str(node_red_bin), "--userDir", str(cls.temp_dir), str(cls.temp_dir / "flows.json")]
            if os.name == "nt"
            else [str(node_red_bin), "--userDir", str(cls.temp_dir), str(cls.temp_dir / "flows.json")]
        )
        cls.process = subprocess.Popen(
            cmd,
            cwd=str(cls.temp_dir),
            stdout=cls._log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )

        cls._wait_until_ready(timeout_s=25.0)

    @classmethod
    def _wait_until_ready(cls, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                logs = cls.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Node-RED exited early ({cls.process.returncode}):\n{logs}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=1.5)
                conn.request("GET", "/__test/events")
                resp = conn.getresponse()
                resp.read()
                conn.close()
                if resp.status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.2)
        logs = cls.log_path.read_text(encoding="utf-8", errors="replace")
        raise TimeoutError(f"Node-RED did not become ready on port {cls.port}:\n{logs}")

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "process", None) is not None and cls.process.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(cls.process.pid), "/T", "/F"],
                    capture_output=True,
                    text=True,
                )
            else:
                cls.process.terminate()
                try:
                    cls.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    cls.process.kill()
        if getattr(cls, "_log_file", None) is not None:
            cls._log_file.close()
        if getattr(cls, "junction_path", None) is not None and cls.junction_path.exists():
            if os.name == "nt":
                os.rmdir(cls.junction_path)
            else:
                cls.junction_path.unlink()
        if getattr(cls, "temp_dir", None) is not None and cls.temp_dir.exists():
            shutil.rmtree(cls.temp_dir, ignore_errors=True)

    def setUp(self) -> None:
        status, _, _ = self._raw_request("POST", "/__test/reset", b"")
        self.assertEqual(status, 200)

    def _raw_request(
        self,
        method: str,
        path: str,
        body: bytes,
        content_type: str | None = "application/json",
    ) -> tuple[int, str, str]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        headers: dict[str, str] = {}
        if content_type is not None:
            headers["Content-Type"] = content_type
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw_text = resp.read().decode("utf-8", errors="replace")
        resp_ct = resp.getheader("Content-Type", "")
        conn.close()
        return resp.status, resp_ct, raw_text

    def _post_json(self, path: str, payload: Any) -> tuple[int, str, dict[str, Any]]:
        status, ct, text = self._raw_request(
            "POST", path, json.dumps(payload).encode("utf-8")
        )
        self.assertIn("application/json", ct.lower(), f"Expected JSON content-type, got {ct!r}")
        return status, ct, json.loads(text)

    def _post_raw(
        self, path: str, raw_body: bytes, content_type: str | None = "application/json"
    ) -> tuple[int, str, dict[str, Any]]:
        status, ct, text = self._raw_request("POST", path, raw_body, content_type=content_type)
        self.assertIn("application/json", ct.lower(), f"Expected JSON content-type, got {ct!r}")
        self.assertNotIn("node_modules", text)
        self.assertNotIn("at Function", text)
        return status, ct, json.loads(text)

    def _get_events(self) -> list[dict[str, Any]]:
        # Small pause ensures asynchronous link delivery completes before readback
        time.sleep(0.05)
        status, _, text = self._raw_request("GET", "/__test/events", b"", content_type=None)
        self.assertEqual(status, 200)
        return json.loads(text)

    def _assert_rejected(
        self,
        status: int,
        body: dict[str, Any],
        expected_field: str | None = None,
        expected_index: int | None = None,
    ) -> None:
        self.assertEqual(status, 400, f"Expected HTTP 400, got {status}: {body}")
        self.assertEqual(body.get("status"), "rejected")
        errors = body.get("errors")
        self.assertIsInstance(errors, list)
        self.assertGreater(len(errors), 0)
        if expected_field is not None:
            self.assertTrue(
                any(e.get("field") == expected_field for e in errors),
                f"Expected error for field {expected_field!r}, got {errors}",
            )
        if expected_index is not None:
            self.assertTrue(
                any(e.get("index") == expected_index for e in errors),
                f"Expected error for index {expected_index!r}, got {errors}",
            )
        self.assertEqual(self._get_events(), [], "Rejected request must emit zero downstream events")

    # ------------------------------------------------------------------
    # Positive cases (P01 - P10)
    # ------------------------------------------------------------------

    def test_P01_valid_complete_live_batch(self) -> None:
        batch = _live_batch()
        status, _, body = self._post_json("/readings?mode=live", batch)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 5})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "live")
        self.assertEqual(events[0]["readingCount"], 5)
        self.assertEqual(events[0]["payload"], batch)

    def test_P02_valid_live_batch_shuffled_order(self) -> None:
        batch = list(reversed(_live_batch()))
        status, _, body = self._post_json("/readings?mode=live", batch)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 5})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"], batch)

    def test_P03_valid_live_batch_without_mode_defaults_to_live(self) -> None:
        batch = _live_batch()
        status, _, body = self._post_json("/readings", batch)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 5})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "live")
        self.assertEqual(events[0]["readingCount"], 5)

    def test_P04_valid_historical_single_object(self) -> None:
        reading = _single_reading()
        status, _, body = self._post_json("/readings?mode=historical", reading)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 1})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "historical")
        self.assertEqual(events[0]["readingCount"], 1)
        self.assertEqual(events[0]["payload"], [reading])

    def test_P05_valid_historical_single_element_array(self) -> None:
        readings = [_single_reading("fridge", "2026-12-20T00:00:00Z", 150, 0.0375)]
        status, _, body = self._post_json("/readings?mode=historical", readings)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 1})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "historical")
        self.assertEqual(events[0]["payload"], readings)

    def test_P06_valid_historical_batch_multiple_timestamps(self) -> None:
        readings = [
            _single_reading("aircon", "2026-12-20T00:00:00Z", 1300, 0.325),
            _single_reading("aircon", "2026-12-20T00:15:00Z", 700, 0.175),
            _single_reading("kettle", "2026-12-20T00:30:00Z", 0, 0.055),
        ]
        status, _, body = self._post_json("/readings?mode=historical", readings)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 3})
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["readingCount"], 3)
        self.assertEqual(events[0]["payload"], readings)

    def test_P07_valid_zero_watts_with_positive_energy(self) -> None:
        reading = _single_reading("aircon", "2026-12-22T12:06:00Z", 0, 0.02)
        status, _, body = self._post_json("/readings?mode=historical", reading)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 1})
        events = self._get_events()
        self.assertEqual(events[0]["payload"][0]["watts"], 0)
        self.assertEqual(events[0]["payload"][0]["energy_kwh"], 0.02)

    def test_P08_valid_zero_watts_and_zero_energy(self) -> None:
        reading = _single_reading("washing_machine", "2026-12-22T12:06:00Z", 0, 0)
        status, _, body = self._post_json("/readings?mode=historical", reading)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 1})
        events = self._get_events()
        self.assertEqual(events[0]["payload"][0]["watts"], 0)
        self.assertEqual(events[0]["payload"][0]["energy_kwh"], 0)

    def test_P09_valid_fractional_second_utc_timestamp(self) -> None:
        readings = [
            _single_reading("lights", "2026-12-22T12:02:00.500Z", 80, 0.003),
            _single_reading("fridge", "2026-12-22T12:02:00.123456Z", 150, 0.005),
        ]
        status, _, body = self._post_json("/readings?mode=historical", readings)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 2})

    def test_P10_valid_leap_day_timestamp(self) -> None:
        reading = _single_reading("fridge", "2024-02-29T23:59:59Z", 150, 0.005)
        status, _, body = self._post_json("/readings?mode=historical", reading)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "accepted", "count": 1})

    # ------------------------------------------------------------------
    # Negative cases (N01 - N28)
    # ------------------------------------------------------------------

    def test_N01_unsupported_and_case_sensitive_mode(self) -> None:
        for bad_mode in ("batch", "LIVE", "Historical"):
            with self.subTest(mode=bad_mode):
                status, _, body = self._post_json(f"/readings?mode={bad_mode}", _live_batch())
                self._assert_rejected(status, body, expected_field="mode")

    def test_N02_empty_mode(self) -> None:
        status, _, body = self._post_json("/readings?mode=", _live_batch())
        self._assert_rejected(status, body, expected_field="mode")

    def test_N03_empty_request_body(self) -> None:
        status, _, body = self._post_raw("/readings?mode=live", b"")
        self._assert_rejected(status, body, expected_field="body")

    def test_N04_empty_array(self) -> None:
        for mode in ("live", "historical"):
            with self.subTest(mode=mode):
                status, _, body = self._post_json(f"/readings?mode={mode}", [])
                self._assert_rejected(status, body, expected_field="body")

    def test_N05_null_request_body(self) -> None:
        status, _, body = self._post_raw("/readings?mode=historical", b"null")
        self._assert_rejected(status, body, expected_field="body")

    def test_N06_primitive_request_body(self) -> None:
        for raw in (b"123", b'"hello"', b"true"):
            with self.subTest(raw=raw):
                status, _, body = self._post_raw("/readings?mode=historical", raw)
                self._assert_rejected(status, body, expected_field="body")

    def test_N07_missing_required_field(self) -> None:
        for field in ("timestamp", "watts", "energy_kwh"):
            with self.subTest(missing_field=field):
                rec = _single_reading()
                del rec[field]
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field=field, expected_index=0)

    def test_N08_unknown_appliance(self) -> None:
        for bad_name in ("heater", "Aircon", "tv"):
            with self.subTest(appliance=bad_name):
                rec = _single_reading(appliance=bad_name)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field="appliance", expected_index=0)

    def test_N09_numeric_string_for_watts(self) -> None:
        rec = _single_reading(watts="1300")
        status, _, body = self._post_json("/readings?mode=historical", rec)
        self._assert_rejected(status, body, expected_field="watts", expected_index=0)

    def test_N10_numeric_string_for_energy_kwh(self) -> None:
        rec = _single_reading(energy_kwh="0.043")
        status, _, body = self._post_json("/readings?mode=historical", rec)
        self._assert_rejected(status, body, expected_field="energy_kwh", expected_index=0)

    def test_N11_negative_watts(self) -> None:
        rec = _single_reading(watts=-0.1)
        status, _, body = self._post_json("/readings?mode=historical", rec)
        self._assert_rejected(status, body, expected_field="watts", expected_index=0)

    def test_N12_negative_energy_kwh(self) -> None:
        rec = _single_reading(energy_kwh=-0.001)
        status, _, body = self._post_json("/readings?mode=historical", rec)
        self._assert_rejected(status, body, expected_field="energy_kwh", expected_index=0)

    def test_N13_boolean_numeric_field(self) -> None:
        for kwargs, field in (({"watts": True}, "watts"), ({"energy_kwh": False}, "energy_kwh")):
            with self.subTest(field=field):
                rec = _single_reading(**kwargs)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field=field, expected_index=0)

    def test_N14_null_numeric_field(self) -> None:
        for kwargs, field in (({"watts": None}, "watts"), ({"energy_kwh": None}, "energy_kwh")):
            with self.subTest(field=field):
                rec = _single_reading(**kwargs)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field=field, expected_index=0)

    def test_N15_invalid_timestamp_string(self) -> None:
        for bad_ts in ("not-a-date", "not-a-dateZ", "2026/12/22 12:02:00Z"):
            with self.subTest(timestamp=bad_ts):
                rec = _single_reading(timestamp=bad_ts)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field="timestamp", expected_index=0)

    def test_N16_invalid_calendar_date(self) -> None:
        for bad_ts in (
            "2026-02-30T12:00:00Z",
            "2025-02-29T12:00:00Z",
            "2026-04-31T00:00:00Z",
            "2026-13-01T00:00:00Z",
        ):
            with self.subTest(timestamp=bad_ts):
                rec = _single_reading(timestamp=bad_ts)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field="timestamp", expected_index=0)

    def test_N17_timestamp_without_utc_indicator(self) -> None:
        rec = _single_reading(timestamp="2026-12-22T12:02:00")
        status, _, body = self._post_json("/readings?mode=historical", rec)
        self._assert_rejected(status, body, expected_field="timestamp", expected_index=0)

    def test_N18_timestamp_with_timezone_offset(self) -> None:
        for bad_ts in ("2026-12-22T20:02:00+08:00", "2026-12-22T12:02:00+00:00", "2026-12-22T12:02:00-05:00"):
            with self.subTest(timestamp=bad_ts):
                rec = _single_reading(timestamp=bad_ts)
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field="timestamp", expected_index=0)

    def test_N19_single_object_in_live_mode(self) -> None:
        for path in ("/readings?mode=live", "/readings"):
            with self.subTest(path=path):
                status, _, body = self._post_json(path, _single_reading())
                self._assert_rejected(status, body, expected_field="body")

    def test_N20_incomplete_live_batch(self) -> None:
        batch = _live_batch()[:4]
        status, _, body = self._post_json("/readings?mode=live", batch)
        self._assert_rejected(status, body, expected_field="batch")

    def test_N21_duplicate_appliance_in_live_batch(self) -> None:
        batch = _live_batch()
        batch[4]["appliance"] = "aircon"
        status, _, body = self._post_json("/readings?mode=live", batch)
        self._assert_rejected(status, body, expected_field="appliance", expected_index=4)

    def test_N22_more_than_five_live_readings(self) -> None:
        batch = _live_batch() + [_single_reading("fridge")]
        status, _, body = self._post_json("/readings?mode=live", batch)
        self._assert_rejected(status, body, expected_field="batch")

    def test_N23_mixed_live_timestamps(self) -> None:
        batch = _live_batch()
        batch[2]["timestamp"] = "2026-12-22T12:04:00Z"
        status, _, body = self._post_json("/readings?mode=live", batch)
        self._assert_rejected(status, body, expected_field="timestamp", expected_index=2)

    def test_N24_invalid_reading_inside_historical_batch(self) -> None:
        batch = [
            _single_reading("fridge", "2026-12-20T00:00:00Z", 150, 0.0375),
            _single_reading("washing_machine", "2026-12-20T00:00:00Z", -10, 0),
            _single_reading("lights", "2026-12-20T00:00:00Z", 80, 0.02),
        ]
        status, _, body = self._post_json("/readings?mode=historical", batch)
        self._assert_rejected(status, body, expected_field="watts", expected_index=1)
        self.assertEqual(body["errors"][0].get("appliance"), "washing_machine")

    def test_N25_malformed_json(self) -> None:
        status, _, body = self._post_raw("/readings?mode=live", b'{"appliance": "aircon", ')
        self._assert_rejected(status, body, expected_field="body")

    def test_N26_repeated_mode_parameters(self) -> None:
        for query in ("mode=live&mode=historical", "mode=live&mode=live"):
            with self.subTest(query=query):
                status, _, body = self._post_json(f"/readings?{query}", _live_batch())
                self._assert_rejected(status, body, expected_field="mode")

    def test_N27_null_or_array_element_inside_batch(self) -> None:
        for bad_elem in (None, [], "string"):
            with self.subTest(elem=bad_elem):
                batch = [_single_reading(), bad_elem]
                status, _, body = self._post_json("/readings?mode=historical", batch)
                self._assert_rejected(status, body, expected_index=1)

    def test_N28_missing_appliance_identifier(self) -> None:
        missing_key = _single_reading()
        del missing_key["appliance"]
        for rec in (missing_key, _single_reading(appliance=None), _single_reading(appliance="")):
            with self.subTest(rec=rec):
                status, _, body = self._post_json("/readings?mode=historical", rec)
                self._assert_rejected(status, body, expected_field="appliance", expected_index=0)

    # ------------------------------------------------------------------
    # Downstream integrity cases (I01 - I07) + bounded error test
    # ------------------------------------------------------------------

    def test_I01_valid_live_produces_exactly_one_batch(self) -> None:
        batch = _live_batch()
        status, _, body = self._post_json("/readings?mode=live", batch)
        self.assertEqual(status, 200)
        self.assertEqual(body["count"], 5)
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "live")
        self.assertEqual(events[0]["readingCount"], 5)
        self.assertIsInstance(events[0]["payload"], list)
        self.assertEqual(len(events[0]["payload"]), 5)

    def test_I02_valid_historical_object_normalised_to_array(self) -> None:
        reading = _single_reading("kettle", "2026-12-22T12:02:00Z", 2200, 0.073)
        status, _, _ = self._post_json("/readings?mode=historical", reading)
        self.assertEqual(status, 200)
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["mode"], "historical")
        self.assertEqual(events[0]["readingCount"], 1)
        self.assertIsInstance(events[0]["payload"], list)
        self.assertEqual(events[0]["payload"], [reading])

    def test_I03_invalid_request_produces_zero_downstream_messages(self) -> None:
        status, _, body = self._post_json("/readings?mode=live", _single_reading())
        self._assert_rejected(status, body)

    def test_I04_mixed_validity_batch_produces_zero_downstream_messages(self) -> None:
        batch = _live_batch()
        batch[3]["watts"] = -5
        status, _, body = self._post_json("/readings?mode=live", batch)
        self._assert_rejected(status, body, expected_field="watts", expected_index=3)

    def test_I05_downstream_message_has_no_http_objects_or_headers(self) -> None:
        status, _, _ = self._post_json("/readings?mode=live", _live_batch())
        self.assertEqual(status, 200)
        events = self._get_events()
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertFalse(ev["hasReq"])
        self.assertFalse(ev["hasRes"])
        self.assertFalse(ev["hasHeaders"])
        self.assertFalse(ev["hasCookies"])
        # Node-RED attaches `_msgid` on message creation and `_event` across link nodes.
        self.assertEqual(
            set(ev["keys"]) - {"_msgid", "_event"},
            {"payload", "mode", "readingCount"},
        )

    def test_I06_reading_values_and_order_preserved_unchanged(self) -> None:
        batch = [
            _single_reading("kettle", "2026-12-22T12:02:00.250Z", 0, 0.073),
            _single_reading("lights", "2026-12-22T12:02:00.250Z", 80.5, 0.002683),
            _single_reading("washing_machine", "2026-12-22T12:02:00.250Z", 0, 0),
            _single_reading("fridge", "2026-12-22T12:02:00.250Z", 150, 0.005),
            _single_reading("aircon", "2026-12-22T12:02:00.250Z", 1300, 0.043333),
        ]
        status, _, _ = self._post_json("/readings?mode=live", batch)
        self.assertEqual(status, 200)
        events = self._get_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"], batch)

    def test_I07_consecutive_valid_and_invalid_requests_isolated(self) -> None:
        live_1 = _live_batch("2026-12-22T12:02:00Z")
        hist_1 = _single_reading("aircon", "2026-12-21T00:00:00Z", 700, 0.175)
        live_2 = _live_batch("2026-12-22T12:04:00Z")

        s1, _, b1 = self._post_json("/readings?mode=live", live_1)
        self.assertEqual((s1, b1), (200, {"status": "accepted", "count": 5}))

        s2, _, b2 = self._post_json("/readings?mode=historical", _single_reading(watts=-1))
        self.assertEqual(s2, 400)
        self.assertEqual(b2["status"], "rejected")

        s3, _, b3 = self._post_json("/readings?mode=historical", hist_1)
        self.assertEqual((s3, b3), (200, {"status": "accepted", "count": 1}))

        s4, _, b4 = self._post_raw("/readings?mode=live", b"{broken")
        self.assertEqual(s4, 400)
        self.assertEqual(b4["status"], "rejected")

        s5, _, b5 = self._post_json("/readings", live_2)
        self.assertEqual((s5, b5), (200, {"status": "accepted", "count": 5}))

        events = self._get_events()
        self.assertEqual(len(events), 3)
        self.assertEqual([e["mode"] for e in events], ["live", "historical", "live"])
        self.assertEqual([e["readingCount"] for e in events], [5, 1, 5])
        self.assertEqual(events[0]["payload"], live_1)
        self.assertEqual(events[1]["payload"], [hist_1])
        self.assertEqual(events[2]["payload"], live_2)

    def test_bounded_error_collection_on_large_malformed_batch(self) -> None:
        bad_batch = [_single_reading(watts=-1, energy_kwh=-1) for _ in range(100)]
        status, _, body = self._post_json("/readings?mode=historical", bad_batch)
        self.assertEqual(status, 400)
        self.assertEqual(body["status"], "rejected")
        self.assertGreater(len(body["errors"]), 1)
        self.assertLessEqual(len(body["errors"]), 50)
        self.assertEqual(self._get_events(), [])


if __name__ == "__main__":
    unittest.main()
