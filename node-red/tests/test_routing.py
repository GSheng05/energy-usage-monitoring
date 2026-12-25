"""Automated integration tests for Node-RED live and historical data routing.

Runs the real Node-RED staging flows (``node-red/flows/ingestion.json`` and
``node-red/flows/routing.json``) together inside an isolated temporary Node-RED
runtime launched directly via ``node node_modules/node-red/red.js`` (no
symlinks, directory junctions, or administrative privileges required).

Run from repository root:
    python -m unittest discover -s node-red/tests -v
    python -m unittest node-red/tests/test_routing.py -v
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


NODE_RED_DIR = Path(__file__).resolve().parents[1]
INGESTION_FLOW_PATH = NODE_RED_DIR / "flows" / "ingestion.json"
ROUTING_FLOW_PATH = NODE_RED_DIR / "flows" / "routing.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"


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


def _generate_30_day_historical_batch() -> list[dict[str, Any]]:
    """Generate 30 days x 96 15-min intervals x 5 appliances = 14,400 readings."""
    appliances = (
        ("fridge", 150, 0.0375),
        ("aircon", 1200, 0.3),
        ("lights", 80, 0.02),
        ("washing_machine", 0, 0.0),
        ("kettle", 0, 0.0),
    )
    start = datetime(2026, 11, 22, 0, 0, 0, tzinfo=timezone.utc)
    readings: list[dict[str, Any]] = []
    for step in range(30 * 96):
        ts = (start + timedelta(minutes=15 * step)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for name, watts, energy_kwh in appliances:
            readings.append(
                {
                    "appliance": name,
                    "timestamp": ts,
                    "watts": watts,
                    "energy_kwh": energy_kwh,
                }
            )
    return readings


def _build_routing_test_harness(
    storage_out_id: str,
    live_out_id: str,
    validated_in_id: str,
) -> list[dict[str, Any]]:
    """Build test-only receiver and internal-injector nodes for the temp runtime."""
    tab_id = "routing_test_harness_tab"

    def _capture_func(bucket_key: str, branch_name: str) -> str:
        return "\n".join([
            f"const mutateTarget = flow.get('mutateTarget') || 'none';",
            f"if (mutateTarget === '{branch_name}' && Array.isArray(msg.payload) && msg.payload.length > 0) {{",
            "    if (msg.payload[0] && typeof msg.payload[0] === 'object') {",
            "        msg.payload[0].watts = 999999;",
            "        msg.payload[0].appliance = 'MUTATED';",
            "    }",
            "    msg.payload.push({ appliance: 'injected_mutation', timestamp: '2099-01-01T00:00:00Z', watts: 1, energy_kwh: 1 });",
            "}",
            f"const events = flow.get('{bucket_key}') || [];",
            "events.push({",
            "    keys: Object.keys(msg),",
            "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
            "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
            "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
            "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
            "    mode: msg.mode,",
            "    readingCount: msg.readingCount,",
            "    payload: msg.payload",
            "});",
            f"flow.set('{bucket_key}', events);",
            "return null;",
        ])

    diag_capture_code = "\n".join([
        "const diags = flow.get('diagEvents') || [];",
        "diags.push(msg.payload);",
        "flow.set('diagEvents', diags);",
        "return null;",
    ])

    get_events_code = "\n".join([
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = {",
        "    storage: flow.get('storageEvents') || [],",
        "    live: flow.get('liveEvents') || [],",
        "    diagnostics: flow.get('diagEvents') || []",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('storageEvents', []);",
        "flow.set('liveEvents', []);",
        "flow.set('diagEvents', []);",
        "flow.set('mutateTarget', 'none');",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    mutate_cfg_code = "\n".join([
        "const target = (msg.payload && msg.payload.target) || 'none';",
        "flow.set('mutateTarget', target);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { mutateTarget: target };",
        "return msg;",
    ])

    inject_internal_code = "\n".join([
        "const spec = msg.payload || {};",
        "const internalMsg = {};",
        "if (!spec.omitPayload) { internalMsg.payload = spec.payload; }",
        "if (!spec.omitMode) { internalMsg.mode = spec.mode; }",
        "if (!spec.omitReadingCount) { internalMsg.readingCount = spec.readingCount; }",
        "const httpReply = {",
        "    _msgid: msg._msgid,",
        "    req: msg.req,",
        "    res: msg.res,",
        "    statusCode: 202,",
        "    headers: { 'content-type': 'application/json; charset=utf-8' },",
        "    payload: { injected: true }",
        "};",
        "return [httpReply, internalMsg];",
    ])

    return [
        {
            "id": tab_id,
            "type": "tab",
            "label": "Routing Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers and internal injector.",
        },
        {
            "id": "routing_test_storage_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test storage in",
            "links": [storage_out_id],
            "x": 140,
            "y": 80,
            "wires": [["routing_test_storage_capture"]],
        },
        {
            "id": "routing_test_storage_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture storage event",
            "func": _capture_func("storageEvents", "storage"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "routing_test_live_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test live in",
            "links": [live_out_id],
            "x": 140,
            "y": 140,
            "wires": [["routing_test_live_capture"]],
        },
        {
            "id": "routing_test_live_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture live event",
            "func": _capture_func("liveEvents", "live"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "routing_test_diag_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture diagnostic event",
            "func": diag_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "routing_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 280,
            "wires": [["routing_test_get_fn"]],
        },
        {
            "id": "routing_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return captured events",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 280,
            "wires": [["routing_test_http_res"]],
        },
        {
            "id": "routing_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 340,
            "wires": [["routing_test_reset_fn"]],
        },
        {
            "id": "routing_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset captured events",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 340,
            "wires": [["routing_test_http_res"]],
        },
        {
            "id": "routing_test_mutate_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/mutate-mode",
            "url": "/__test/mutate-mode",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 400,
            "wires": [["routing_test_mutate_fn"]],
        },
        {
            "id": "routing_test_mutate_fn",
            "type": "function",
            "z": tab_id,
            "name": "Configure mutation target",
            "func": mutate_cfg_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 390,
            "y": 400,
            "wires": [["routing_test_http_res"]],
        },
        {
            "id": "routing_test_inject_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/inject-internal",
            "url": "/__test/inject-internal",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 160,
            "y": 460,
            "wires": [["routing_test_inject_fn"]],
        },
        {
            "id": "routing_test_inject_fn",
            "type": "function",
            "z": tab_id,
            "name": "Emit internal message",
            "func": inject_internal_code,
            "outputs": 2,
            "noerr": 0,
            "libs": [],
            "x": 390,
            "y": 460,
            "wires": [["routing_test_http_res"], ["routing_test_inject_out"]],
        },
        {
            "id": "routing_test_inject_out",
            "type": "link out",
            "z": tab_id,
            "name": "Test internal inject out",
            "mode": "link",
            "links": [validated_in_id],
            "x": 620,
            "y": 480,
            "wires": [],
        },
        {
            "id": "routing_test_http_res",
            "type": "http response",
            "z": tab_id,
            "name": "Test HTTP response",
            "statusCode": "",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 640,
            "y": 340,
            "wires": [],
        },
    ]


class RoutingFlowTests(unittest.TestCase):
    """End-to-end tests running ingestion.json + routing.json in real Node-RED."""

    temp_dir: Path
    port: int
    process: subprocess.Popen[str]
    log_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        if not INGESTION_FLOW_PATH.is_file():
            raise FileNotFoundError(f"Missing ingestion flow: {INGESTION_FLOW_PATH}")
        if not ROUTING_FLOW_PATH.is_file():
            raise FileNotFoundError(f"Missing routing flow: {ROUTING_FLOW_PATH}")
        if not NODE_RED_ENTRY.is_file():
            raise FileNotFoundError(f"Missing Node-RED entry script: {NODE_RED_ENTRY}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="routing-test-"))
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))

        # Verify Link Out -> Link In contract between exported staging files
        ing_out = next(
            (n for n in ingestion_nodes if n.get("id") == "ingestion_validated_out"),
            None,
        )
        rt_in = next(
            (n for n in routing_nodes if n.get("type") == "link in" and n.get("name") == "Validated readings in"),
            None,
        )
        storage_out = next(
            (n for n in routing_nodes if n.get("type") == "link out" and n.get("name") == "Storage out"),
            None,
        )
        live_out = next(
            (n for n in routing_nodes if n.get("type") == "link out" and n.get("name") == "Live processing out"),
            None,
        )
        if not (ing_out and rt_in and storage_out and live_out):
            raise AssertionError("Required ingestion/routing Link nodes were not found in exports")

        # Attach test-only receivers solely inside the temporary combined flows.json
        storage_out["links"] = list(storage_out.get("links") or []) + ["routing_test_storage_in"]
        live_out["links"] = list(live_out.get("links") or []) + ["routing_test_live_in"]
        rt_in["links"] = list(rt_in.get("links") or []) + ["routing_test_inject_out"]

        # Tap the routing contract guard diagnostic output in the temp copy when present
        guard_node = next(
            (n for n in routing_nodes if n.get("id") == "routing_validate_contract"),
            None,
        )
        if guard_node and isinstance(guard_node.get("wires"), list) and len(guard_node["wires"]) >= 2:
            guard_node["wires"][1] = list(guard_node["wires"][1]) + ["routing_test_diag_capture"]

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + _build_routing_test_harness(storage_out["id"], live_out["id"], rt_in["id"])
        )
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

        # Launch Node-RED directly with Node.js + temporary userDir (no junctions/symlinks)
        cls._log_file = cls.log_path.open("w", encoding="utf-8")
        cmd = [
            "node",
            str(NODE_RED_ENTRY),
            "--userDir",
            str(cls.temp_dir),
            str(cls.temp_dir / "flows.json"),
        ]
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
        if getattr(cls, "temp_dir", None) is not None and cls.temp_dir.exists():
            shutil.rmtree(cls.temp_dir, ignore_errors=True)

    def setUp(self) -> None:
        status, _ = self._request_json("POST", "/__test/reset", {})
        self.assertEqual(status, 200)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Any | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers: dict[str, str] = {}
        body = b""
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw_text = resp.read().decode("utf-8", errors="replace")
        conn.close()
        return resp.status, json.loads(raw_text)

    def _get_captured(self, wait_s: float = 0.06) -> dict[str, list[dict[str, Any]]]:
        time.sleep(wait_s)
        status, body = self._request_json("GET", "/__test/events", timeout=20.0)
        self.assertEqual(status, 200)
        return body

    # ------------------------------------------------------------------
    # Routing tests (R01 - R15)
    # ------------------------------------------------------------------

    def test_R01_valid_live_batch_emits_one_storage_message(self) -> None:
        batch = _live_batch()
        status, body = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["storage"][0]["payload"], batch)

    def test_R02_valid_live_batch_emits_one_live_processing_message(self) -> None:
        batch = _live_batch()
        status, body = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(len(captured["live"]), 1)
        self.assertEqual(captured["live"][0]["payload"], batch)

    def test_R03_historical_object_emits_one_storage_message(self) -> None:
        reading = _single_reading()
        status, body = self._request_json("POST", "/readings?mode=historical", reading)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 1}))
        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["storage"][0]["payload"], [reading])

    def test_R04_historical_object_emits_zero_live_processing_messages(self) -> None:
        reading = _single_reading()
        status, body = self._request_json("POST", "/readings?mode=historical", reading)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 1}))
        captured = self._get_captured()
        self.assertEqual(captured["live"], [])

    def test_R05_historical_array_emits_one_storage_message(self) -> None:
        readings = [
            _single_reading("aircon", "2026-12-20T00:00:00Z", 1300, 0.325),
            _single_reading("fridge", "2026-12-20T00:15:00Z", 150, 0.0375),
        ]
        status, body = self._request_json("POST", "/readings?mode=historical", readings)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 2}))
        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["storage"][0]["payload"], readings)

    def test_R06_historical_array_emits_zero_live_processing_messages(self) -> None:
        readings = _live_batch("2026-12-20T00:00:00Z")
        status, body = self._request_json("POST", "/readings?mode=historical", readings)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["live"], [])

    def test_R07_invalid_http_request_emits_zero_messages_on_both_branches(self) -> None:
        status, body = self._request_json("POST", "/readings?mode=live", _single_reading())
        self.assertEqual(status, 400)
        self.assertEqual(body["status"], "rejected")
        captured = self._get_captured()
        self.assertEqual(captured["storage"], [])
        self.assertEqual(captured["live"], [])

    def test_R08_mixed_validity_batch_emits_zero_messages_on_both_branches(self) -> None:
        batch = _live_batch()
        batch[3]["watts"] = -5
        status, body = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 400)
        self.assertEqual(body["status"], "rejected")
        captured = self._get_captured()
        self.assertEqual(captured["storage"], [])
        self.assertEqual(captured["live"], [])

    def test_R09_reading_order_and_values_preserved(self) -> None:
        batch = [
            _single_reading("kettle", "2026-12-22T12:02:00.250Z", 0, 0.073),
            _single_reading("lights", "2026-12-22T12:02:00.250Z", 80.5, 0.002683),
            _single_reading("washing_machine", "2026-12-22T12:02:00.250Z", 0, 0),
            _single_reading("fridge", "2026-12-22T12:02:00.250Z", 150, 0.005),
            _single_reading("aircon", "2026-12-22T12:02:00.250Z", 1300, 0.043333),
        ]
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["storage"][0]["payload"], batch)
        self.assertEqual(captured["live"][0]["payload"], batch)

    def test_R10_readingCount_and_mode_preserved(self) -> None:
        s1, _ = self._request_json("POST", "/readings?mode=live", _live_batch())
        self.assertEqual(s1, 200)
        hist = [
            _single_reading("fridge", "2026-12-20T00:00:00Z", 150, 0.0375),
            _single_reading("lights", "2026-12-20T00:15:00Z", 80, 0.02),
            _single_reading("kettle", "2026-12-20T00:30:00Z", 0, 0.05),
        ]
        s2, _ = self._request_json("POST", "/readings?mode=historical", hist)
        self.assertEqual(s2, 200)

        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 2)
        self.assertEqual(captured["storage"][0]["mode"], "live")
        self.assertEqual(captured["storage"][0]["readingCount"], 5)
        self.assertEqual(captured["storage"][1]["mode"], "historical")
        self.assertEqual(captured["storage"][1]["readingCount"], 3)

        self.assertEqual(len(captured["live"]), 1)
        self.assertEqual(captured["live"][0]["mode"], "live")
        self.assertEqual(captured["live"][0]["readingCount"], 5)

    def test_R11_consecutive_historical_and_live_requests_isolated(self) -> None:
        h1 = _single_reading("aircon", "2026-12-19T00:00:00Z", 1200, 0.3)
        l1 = _live_batch("2026-12-22T12:02:00Z")
        h2 = [_single_reading("fridge", "2026-12-19T00:15:00Z", 150, 0.0375)]
        l2 = _live_batch("2026-12-22T12:04:00Z")

        for path, payload, expected_count in (
            ("/readings?mode=historical", h1, 1),
            ("/readings?mode=live", l1, 5),
            ("/readings?mode=historical", h2, 1),
            ("/readings", l2, 5),
        ):
            status, body = self._request_json("POST", path, payload)
            self.assertEqual((status, body), (200, {"status": "accepted", "count": expected_count}))

        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 4)
        self.assertEqual([e["mode"] for e in captured["storage"]], ["historical", "live", "historical", "live"])
        self.assertEqual(captured["storage"][0]["payload"], [h1])
        self.assertEqual(captured["storage"][1]["payload"], l1)
        self.assertEqual(captured["storage"][2]["payload"], h2)
        self.assertEqual(captured["storage"][3]["payload"], l2)

        self.assertEqual(len(captured["live"]), 2)
        self.assertEqual([e["mode"] for e in captured["live"]], ["live", "live"])
        self.assertEqual(captured["live"][0]["payload"], l1)
        self.assertEqual(captured["live"][1]["payload"], l2)

    def test_R12_consecutive_live_requests_no_duplicate_events(self) -> None:
        batches = [
            _live_batch("2026-12-22T12:02:00Z"),
            _live_batch("2026-12-22T12:04:00Z"),
            _live_batch("2026-12-22T12:06:00Z"),
        ]
        for b in batches:
            status, body = self._request_json("POST", "/readings?mode=live", b)
            self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))

        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 3)
        self.assertEqual(len(captured["live"]), 3)
        self.assertEqual([e["payload"][0]["timestamp"] for e in captured["storage"]], [
            "2026-12-22T12:02:00Z",
            "2026-12-22T12:04:00Z",
            "2026-12-22T12:06:00Z",
        ])
        self.assertEqual([e["payload"][0]["timestamp"] for e in captured["live"]], [
            "2026-12-22T12:02:00Z",
            "2026-12-22T12:04:00Z",
            "2026-12-22T12:06:00Z",
        ])

    def test_R13_historical_14400_readings_remains_one_batch(self) -> None:
        big_batch = _generate_30_day_historical_batch()
        self.assertEqual(len(big_batch), 14400)

        status, body = self._request_json("POST", "/readings?mode=historical", big_batch, timeout=20.0)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 14400}))

        captured = self._get_captured(wait_s=0.15)
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["live"], [])
        ev = captured["storage"][0]
        self.assertEqual(ev["mode"], "historical")
        self.assertEqual(ev["readingCount"], 14400)
        self.assertIsInstance(ev["payload"], list)
        self.assertEqual(len(ev["payload"]), 14400)
        self.assertEqual(ev["payload"][0], big_batch[0])
        self.assertEqual(ev["payload"][-1], big_batch[-1])

    def test_R14_no_http_references_reach_either_branch(self) -> None:
        status, _ = self._request_json("POST", "/readings?mode=live", _live_batch())
        self.assertEqual(status, 200)
        captured = self._get_captured()
        for branch in ("storage", "live"):
            with self.subTest(branch=branch):
                self.assertEqual(len(captured[branch]), 1)
                ev = captured[branch][0]
                self.assertFalse(ev["hasReq"])
                self.assertFalse(ev["hasRes"])
                self.assertFalse(ev["hasHeaders"])
                self.assertFalse(ev["hasCookies"])
                self.assertEqual(
                    set(ev["keys"]) - {"_msgid", "_event"},
                    {"payload", "mode", "readingCount"},
                )

    def test_R15_mutating_one_branch_does_not_affect_other_branch(self) -> None:
        batch = _live_batch()
        for mutate_target in ("storage", "live"):
            with self.subTest(mutate_target=mutate_target):
                s_reset, _ = self._request_json("POST", "/__test/reset", {})
                self.assertEqual(s_reset, 200)
                s_cfg, _ = self._request_json("POST", "/__test/mutate-mode", {"target": mutate_target})
                self.assertEqual(s_cfg, 200)

                s_post, _ = self._request_json("POST", "/readings?mode=live", batch)
                self.assertEqual(s_post, 200)

                captured = self._get_captured()
                self.assertEqual(len(captured["storage"]), 1)
                self.assertEqual(len(captured["live"]), 1)
                other_branch = "live" if mutate_target == "storage" else "storage"
                # Confirm the mutation actually took effect on the targeted branch...
                self.assertEqual(captured[mutate_target][0]["payload"][0]["watts"], 999999)
                self.assertEqual(len(captured[mutate_target][0]["payload"]), 6)
                # ...while the other branch still observes the exact original unmutated batch.
                self.assertEqual(captured[other_branch][0]["payload"], batch)

    # ------------------------------------------------------------------
    # Internal contract tests (R16 - R20)
    # ------------------------------------------------------------------

    def _assert_internal_rejected(self, spec: dict[str, Any]) -> None:
        status, body = self._request_json("POST", "/__test/inject-internal", spec)
        self.assertEqual((status, body), (202, {"injected": True}))
        captured = self._get_captured()
        self.assertEqual(captured["storage"], [], "Malformed internal message must not reach Storage out")
        self.assertEqual(captured["live"], [], "Malformed internal message must not reach Live processing out")
        self.assertEqual(len(captured["diagnostics"]), 1, "Expected one controlled diagnostic event")
        diag = captured["diagnostics"][0]
        self.assertEqual(diag.get("event"), "routing_contract_violation")
        self.assertTrue(diag.get("reason"))
        # Ensure full reading payloads are not leaked into diagnostics
        self.assertNotIn("payload", diag)

    def test_R16_unsupported_internal_mode(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch(),
            "mode": "replay",
            "readingCount": 5,
        })

    def test_R17_missing_internal_mode(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch(),
            "omitMode": True,
            "readingCount": 5,
        })

    def test_R18_empty_internal_payload(self) -> None:
        self._assert_internal_rejected({
            "payload": [],
            "mode": "historical",
            "readingCount": 0,
        })

    def test_R19_incorrect_readingCount(self) -> None:
        self._assert_internal_rejected({
            "payload": [_single_reading()],
            "mode": "historical",
            "readingCount": 2,
        })

    def test_R20_incomplete_internal_live_batch(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch()[:4],
            "mode": "live",
            "readingCount": 4,
        })


if __name__ == "__main__":
    unittest.main()
