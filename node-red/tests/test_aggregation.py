"""Automated integration tests for stateless household power aggregation.

Runs all three real Node-RED staging flows (``ingestion.json``, ``routing.json``,
and ``aggregation.json``) together inside an isolated temporary Node-RED runtime
launched directly via ``node node_modules/node-red/red.js`` (no directory
junctions, symlinks, or administrative privileges required).

Run from repository root:
    python -m unittest node-red/tests/test_aggregation.py -v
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


NODE_RED_DIR = Path(__file__).resolve().parents[1]
INGESTION_FLOW_PATH = NODE_RED_DIR / "flows" / "ingestion.json"
ROUTING_FLOW_PATH = NODE_RED_DIR / "flows" / "routing.json"
AGGREGATION_FLOW_PATH = NODE_RED_DIR / "flows" / "aggregation.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _live_batch(
    timestamp: str = "2026-12-22T12:02:00Z",
    watts_map: dict[str, Any] | None = None,
    energy_map: dict[str, Any] | None = None,
    order: tuple[str, ...] = ("fridge", "aircon", "lights", "washing_machine", "kettle"),
) -> list[dict[str, Any]]:
    default_watts: dict[str, Any] = {
        "fridge": 150,
        "aircon": 1300,
        "lights": 80,
        "washing_machine": 0,
        "kettle": 2200,
    }
    default_energy: dict[str, Any] = {
        "fridge": 0.005,
        "aircon": 0.043,
        "lights": 0.003,
        "washing_machine": 0,
        "kettle": 0.073,
    }
    if watts_map:
        default_watts.update(watts_map)
    if energy_map:
        default_energy.update(energy_map)
    return [
        {
            "appliance": name,
            "timestamp": timestamp,
            "watts": default_watts[name],
            "energy_kwh": default_energy[name],
        }
        for name in order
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


def _generate_14400_historical_batch() -> list[dict[str, Any]]:
    """30 full days x 96 15-min intervals x 5 appliances = 14,400 readings."""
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


def _generate_realistic_preload_daily_batches() -> list[list[dict[str, Any]]]:
    """Generate a realistic 14,755-reading simulator historical preload split by MYT day.

    - 30 full MYT days: 96 x 15-min intervals x 5 appliances = 480 readings/day (14,400)
    - Partial current MYT day (00:00 to 17:30 MYT inclusive): 71 intervals x 5 = 355 readings
    Total: 31 daily batches = 14,755 readings.
    """
    myt = timezone(timedelta(hours=8))
    appliances = (
        ("fridge", 150, 0.0375),
        ("aircon", 700, 0.175),
        ("lights", 80, 0.02),
        ("washing_machine", 0, 0.0),
        ("kettle", 0, 0.0),
    )
    start_myt = datetime(2026, 11, 22, 0, 0, 0, tzinfo=myt)
    daily_batches: list[list[dict[str, Any]]] = []

    for day_idx in range(31):
        intervals = 96 if day_idx < 30 else 71  # Day 31 covers 00:00..17:30 MYT inclusive
        day_start = start_myt + timedelta(days=day_idx)
        batch: list[dict[str, Any]] = []
        for step in range(intervals):
            ts_utc = (day_start + timedelta(minutes=15 * step)).astimezone(timezone.utc)
            ts_str = ts_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            for name, watts, energy_kwh in appliances:
                batch.append(
                    {
                        "appliance": name,
                        "timestamp": ts_str,
                        "watts": watts,
                        "energy_kwh": energy_kwh,
                    }
                )
        daily_batches.append(batch)
    return daily_batches


def _build_aggregation_test_harness(
    live_readings_out_id: str,
    alert_out_id: str,
    storage_out_id: str,
    agg_live_in_id: str,
) -> list[dict[str, Any]]:
    """Build test-only receivers and internal injector appended only in temp runtime."""
    tab_id = "aggregation_test_harness_tab"

    def _agg_capture_func(bucket_key: str, branch_name: str) -> str:
        return "\n".join([
            "const mutateTarget = flow.get('mutateTarget') || 'none';",
            f"if (mutateTarget === '{branch_name}' && msg.payload && typeof msg.payload === 'object') {{",
            "    msg.payload.totalWatts = 999999;",
            "    msg.payload.timestamp = 'MUTATED';",
            "    if (Array.isArray(msg.payload.readings) && msg.payload.readings.length > 0) {",
            "        msg.payload.readings[0].watts = 999999;",
            "        msg.payload.readings[0].appliance = 'MUTATED';",
            "        msg.payload.readings.push({ appliance: 'injected', timestamp: '2099-01-01T00:00:00Z', watts: 1, energy_kwh: 1 });",
            "    }",
            "}",
            f"const events = flow.get('{bucket_key}') || [];",
            "events.push({",
            "    keys: Object.keys(msg),",
            "    payloadKeys: msg.payload && typeof msg.payload === 'object' ? Object.keys(msg.payload) : [],",
            "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
            "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
            "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
            "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
            "    payload: msg.payload",
            "});",
            f"flow.set('{bucket_key}', events);",
            "return null;",
        ])

    storage_capture_code = "\n".join([
        "const events = flow.get('storageEvents') || [];",
        "events.push({",
        "    mode: msg.mode,",
        "    readingCount: msg.readingCount,",
        "    payloadLength: Array.isArray(msg.payload) ? msg.payload.length : null,",
        "    first: Array.isArray(msg.payload) && msg.payload.length > 0 ? msg.payload[0] : null,",
        "    last: Array.isArray(msg.payload) && msg.payload.length > 0 ? msg.payload[msg.payload.length - 1] : null",
        "});",
        "flow.set('storageEvents', events);",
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
        "    dashboard: flow.get('dashboardEvents') || [],",
        "    alert: flow.get('alertEvents') || [],",
        "    storage: flow.get('storageEvents') || [],",
        "    diagnostics: flow.get('diagEvents') || []",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('dashboardEvents', []);",
        "flow.set('alertEvents', []);",
        "flow.set('storageEvents', []);",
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

    inject_live_code = "\n".join([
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
            "label": "Aggregation Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers and internal injector.",
        },
        {
            "id": "aggregation_test_dash_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test dashboard in",
            "links": [live_readings_out_id],
            "x": 140,
            "y": 80,
            "wires": [["aggregation_test_dash_capture"]],
        },
        {
            "id": "aggregation_test_dash_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture dashboard event",
            "func": _agg_capture_func("dashboardEvents", "dashboard"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "aggregation_test_alert_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test alert in",
            "links": [alert_out_id],
            "x": 140,
            "y": 140,
            "wires": [["aggregation_test_alert_capture"]],
        },
        {
            "id": "aggregation_test_alert_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture alert event",
            "func": _agg_capture_func("alertEvents", "alert"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "aggregation_test_storage_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test storage in",
            "links": [storage_out_id],
            "x": 140,
            "y": 200,
            "wires": [["aggregation_test_storage_capture"]],
        },
        {
            "id": "aggregation_test_storage_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture storage event",
            "func": storage_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "aggregation_test_diag_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture diagnostic event",
            "func": diag_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 260,
            "wires": [[]],
        },
        {
            "id": "aggregation_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 340,
            "wires": [["aggregation_test_get_fn"]],
        },
        {
            "id": "aggregation_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return captured events",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 340,
            "wires": [["aggregation_test_http_res"]],
        },
        {
            "id": "aggregation_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 400,
            "wires": [["aggregation_test_reset_fn"]],
        },
        {
            "id": "aggregation_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset captured events",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 400,
            "wires": [["aggregation_test_http_res"]],
        },
        {
            "id": "aggregation_test_mutate_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/mutate-mode",
            "url": "/__test/mutate-mode",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 460,
            "wires": [["aggregation_test_mutate_fn"]],
        },
        {
            "id": "aggregation_test_mutate_fn",
            "type": "function",
            "z": tab_id,
            "name": "Configure mutation target",
            "func": mutate_cfg_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 390,
            "y": 460,
            "wires": [["aggregation_test_http_res"]],
        },
        {
            "id": "aggregation_test_inject_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/inject-live",
            "url": "/__test/inject-live",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 520,
            "wires": [["aggregation_test_inject_fn"]],
        },
        {
            "id": "aggregation_test_inject_fn",
            "type": "function",
            "z": tab_id,
            "name": "Emit internal live message",
            "func": inject_live_code,
            "outputs": 2,
            "noerr": 0,
            "libs": [],
            "x": 390,
            "y": 520,
            "wires": [["aggregation_test_http_res"], ["aggregation_test_inject_out"]],
        },
        {
            "id": "aggregation_test_inject_out",
            "type": "link out",
            "z": tab_id,
            "name": "Test internal inject out",
            "mode": "link",
            "links": [agg_live_in_id],
            "x": 620,
            "y": 540,
            "wires": [],
        },
        {
            "id": "aggregation_test_http_res",
            "type": "http response",
            "z": tab_id,
            "name": "Test HTTP response",
            "statusCode": "",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 640,
            "y": 400,
            "wires": [],
        },
    ]


class AggregationFlowTests(unittest.TestCase):
    """End-to-end tests running ingestion + routing + aggregation in real Node-RED."""

    temp_dir: Path
    port: int
    process: subprocess.Popen[str]
    log_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        for path in (INGESTION_FLOW_PATH, ROUTING_FLOW_PATH, AGGREGATION_FLOW_PATH, NODE_RED_ENTRY):
            if not path.is_file():
                raise FileNotFoundError(f"Required file not found: {path}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="aggregation-test-"))
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))
        aggregation_nodes = json.loads(AGGREGATION_FLOW_PATH.read_text(encoding="utf-8"))

        storage_out = next(
            (n for n in routing_nodes if n.get("id") == "routing_storage_out"),
            None,
        )
        agg_live_in = next(
            (n for n in aggregation_nodes if n.get("type") == "link in" and n.get("name") == "Live processing in"),
            None,
        )
        live_readings_out = next(
            (n for n in aggregation_nodes if n.get("type") == "link out" and n.get("name") == "Live readings out"),
            None,
        )
        alert_out = next(
            (n for n in aggregation_nodes if n.get("type") == "link out" and n.get("name") == "Alert processing out"),
            None,
        )
        if not (storage_out and agg_live_in and live_readings_out and alert_out):
            raise AssertionError("Required routing/aggregation Link nodes were not found in exports")

        # Attach test-only receivers solely inside the temporary combined flows.json
        storage_out["links"] = list(storage_out.get("links") or []) + ["aggregation_test_storage_in"]
        live_readings_out["links"] = list(live_readings_out.get("links") or []) + ["aggregation_test_dash_in"]
        alert_out["links"] = list(alert_out.get("links") or []) + ["aggregation_test_alert_in"]
        agg_live_in["links"] = list(agg_live_in.get("links") or []) + ["aggregation_test_inject_out"]

        # Tap aggregation diagnostic output in the temp copy when present
        agg_fn = next(
            (n for n in aggregation_nodes if n.get("id") == "aggregation_compute_total"),
            None,
        )
        if agg_fn and isinstance(agg_fn.get("wires"), list) and len(agg_fn["wires"]) >= 2:
            agg_fn["wires"][1] = list(agg_fn["wires"][1]) + ["aggregation_test_diag_capture"]

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + aggregation_nodes
            + _build_aggregation_test_harness(
                live_readings_out["id"],
                alert_out["id"],
                storage_out["id"],
                agg_live_in["id"],
            )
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

        # Launch Node-RED directly via Node.js + temporary userDir (zero junctions/symlinks)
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
    # Functional tests (A01 - A12)
    # ------------------------------------------------------------------

    def test_A01_standard_batch_produces_3730W(self) -> None:
        batch = _live_batch()
        status, body = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(len(captured["dashboard"]), 1)
        self.assertEqual(len(captured["alert"]), 1)
        expected = {"timestamp": "2026-12-22T12:02:00Z", "readings": batch, "totalWatts": 3730}
        self.assertEqual(captured["dashboard"][0]["payload"], expected)
        self.assertEqual(captured["alert"][0]["payload"], expected)

    def test_A02_shuffled_appliance_order_produces_same_total(self) -> None:
        batch = _live_batch(order=("kettle", "washing_machine", "lights", "aircon", "fridge"))
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"][0]["payload"]["totalWatts"], 3730)
        self.assertEqual(captured["alert"][0]["payload"]["totalWatts"], 3730)

    def test_A03_all_appliances_off_produces_0W(self) -> None:
        zeros = {k: 0 for k in ("fridge", "aircon", "lights", "washing_machine", "kettle")}
        batch = _live_batch(watts_map=zeros, energy_map=zeros)
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"][0]["payload"]["totalWatts"], 0)
        self.assertEqual(captured["alert"][0]["payload"]["totalWatts"], 0)

    def test_A04_one_active_appliance_produces_its_wattage(self) -> None:
        batch = _live_batch(
            watts_map={"fridge": 0, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 0}
        )
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"][0]["payload"]["totalWatts"], 80)
        self.assertEqual(captured["alert"][0]["payload"]["totalWatts"], 80)

    def test_A05_fractional_wattage_produces_accurate_total(self) -> None:
        batch = _live_batch(
            watts_map={
                "fridge": 150.25,
                "aircon": 1299.5,
                "lights": 80.125,
                "washing_machine": 0.5,
                "kettle": 2199.625,
            }
        )
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertAlmostEqual(captured["dashboard"][0]["payload"]["totalWatts"], 3730.0, places=9)
        self.assertEqual(captured["dashboard"][0]["payload"]["readings"][2]["watts"], 80.125)

    def test_A06_zero_watts_with_positive_interval_energy_remains_valid(self) -> None:
        batch = _live_batch(
            watts_map={"fridge": 0, "aircon": 0, "lights": 0, "washing_machine": 0, "kettle": 0},
            energy_map={"fridge": 0.005, "aircon": 0.02, "lights": 0, "washing_machine": 0, "kettle": 0.055},
        )
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        payload = captured["dashboard"][0]["payload"]
        self.assertEqual(payload["totalWatts"], 0)
        self.assertEqual(payload["readings"][1]["energy_kwh"], 0.02)
        self.assertEqual(payload["readings"][4]["energy_kwh"], 0.055)

    def test_A07_changing_energy_kwh_alone_does_not_change_totalWatts(self) -> None:
        b1 = _live_batch(
            timestamp="2026-12-22T12:02:00Z",
            energy_map={"fridge": 0, "aircon": 0, "lights": 0, "washing_machine": 0, "kettle": 0},
        )
        b2 = _live_batch(
            timestamp="2026-12-22T12:04:00Z",
            energy_map={"fridge": 1.5, "aircon": 2.5, "lights": 0.5, "washing_machine": 3.0, "kettle": 4.0},
        )
        for b in (b1, b2):
            status, _ = self._request_json("POST", "/readings?mode=live", b)
            self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(len(captured["dashboard"]), 2)
        self.assertEqual(captured["dashboard"][0]["payload"]["totalWatts"], 3730)
        self.assertEqual(captured["dashboard"][1]["payload"]["totalWatts"], 3730)

    def test_A08_simulated_timestamp_preserved_exactly(self) -> None:
        ts = "2024-02-29T23:58:00.250Z"
        batch = _live_batch(timestamp=ts)
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"][0]["payload"]["timestamp"], ts)
        self.assertEqual(captured["alert"][0]["payload"]["timestamp"], ts)

    def test_A09_original_readings_and_ordering_preserved(self) -> None:
        batch = _live_batch(
            timestamp="2026-12-22T12:02:00.500Z",
            order=("lights", "kettle", "fridge", "washing_machine", "aircon"),
        )
        status, _ = self._request_json("POST", "/readings?mode=live", batch)
        self.assertEqual(status, 200)
        captured = self._get_captured()
        for branch in ("dashboard", "alert"):
            ev = captured[branch][0]
            self.assertEqual(set(ev["payloadKeys"]), {"timestamp", "readings", "totalWatts"})
            self.assertEqual(ev["payload"]["readings"], batch)
            self.assertFalse(ev["hasReq"])
            self.assertFalse(ev["hasRes"])
            self.assertFalse(ev["hasHeaders"])
            self.assertFalse(ev["hasCookies"])

    def test_A10_dashboard_output_receives_exactly_one_message(self) -> None:
        status, _ = self._request_json("POST", "/readings?mode=live", _live_batch())
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(len(captured["dashboard"]), 1)

    def test_A11_alert_processing_output_receives_exactly_one_message(self) -> None:
        status, _ = self._request_json("POST", "/readings?mode=live", _live_batch())
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(len(captured["alert"]), 1)

    def test_A12_mutation_of_either_output_does_not_affect_other(self) -> None:
        batch = _live_batch()
        expected = {"timestamp": "2026-12-22T12:02:00Z", "readings": batch, "totalWatts": 3730}
        for mutate_target in ("dashboard", "alert"):
            with self.subTest(mutate_target=mutate_target):
                self.assertEqual(self._request_json("POST", "/__test/reset", {})[0], 200)
                self.assertEqual(
                    self._request_json("POST", "/__test/mutate-mode", {"target": mutate_target})[0],
                    200,
                )
                self.assertEqual(self._request_json("POST", "/readings?mode=live", batch)[0], 200)
                captured = self._get_captured()
                other = "alert" if mutate_target == "dashboard" else "dashboard"
                # Verify the targeted branch actually mutated in-place...
                self.assertEqual(captured[mutate_target][0]["payload"]["totalWatts"], 999999)
                self.assertEqual(len(captured[mutate_target][0]["payload"]["readings"]), 6)
                # ...while the other branch still holds the untouched snapshot.
                self.assertEqual(captured[other][0]["payload"], expected)

    # ------------------------------------------------------------------
    # Synchronisation tests (A13 - A18)
    # ------------------------------------------------------------------

    def test_A13_consecutive_live_batches_calculated_independently(self) -> None:
        batches = [
            _live_batch(
                timestamp="2026-12-22T12:02:00Z",
                watts_map={"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 0},
            ),
            _live_batch(
                timestamp="2026-12-22T12:04:00Z",
                watts_map={"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 0},
            ),
            _live_batch(
                timestamp="2026-12-22T12:06:00Z",
                watts_map={"fridge": 0, "aircon": 700, "lights": 80, "washing_machine": 500, "kettle": 0},
            ),
        ]
        for b in batches:
            self.assertEqual(self._request_json("POST", "/readings?mode=live", b)[0], 200)
        captured = self._get_captured()
        self.assertEqual([e["payload"]["totalWatts"] for e in captured["dashboard"]], [230, 1530, 1280])
        self.assertEqual([e["payload"]["totalWatts"] for e in captured["alert"]], [230, 1530, 1280])

    def test_A14_prevents_false_intermediate_3730W_total(self) -> None:
        prev_batch = _live_batch(
            timestamp="2026-12-22T12:02:00Z",
            watts_map={"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 0},
        )
        # Kettle deliberately placed BEFORE aircon so per-reading aggregation would
        # falsely spike to 150 + 1300 + 80 + 0 + 2200 = 3730 W before aircon turns off.
        next_batch = _live_batch(
            timestamp="2026-12-22T12:04:00Z",
            watts_map={"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 2200},
            order=("fridge", "kettle", "lights", "washing_machine", "aircon"),
        )
        self.assertEqual(self._request_json("POST", "/readings?mode=live", prev_batch)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=live", next_batch)[0], 200)

        captured = self._get_captured()
        dash_totals = [e["payload"]["totalWatts"] for e in captured["dashboard"]]
        alert_totals = [e["payload"]["totalWatts"] for e in captured["alert"]]
        self.assertEqual(dash_totals, [1530, 2430])
        self.assertEqual(alert_totals, [1530, 2430])
        self.assertNotIn(3730, dash_totals)
        self.assertNotIn(3730, alert_totals)

    def test_A15_historical_single_reading_emits_zero_aggregation_events(self) -> None:
        status, _ = self._request_json("POST", "/readings?mode=historical", _single_reading())
        self.assertEqual(status, 200)
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"], [])
        self.assertEqual(captured["alert"], [])
        self.assertEqual(len(captured["storage"]), 1)

    def test_A16_historical_14400_batch_emits_zero_aggregation_events(self) -> None:
        big = _generate_14400_historical_batch()
        status, body = self._request_json("POST", "/readings?mode=historical", big, timeout=20.0)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 14400}))
        captured = self._get_captured(wait_s=0.15)
        self.assertEqual(captured["dashboard"], [])
        self.assertEqual(captured["alert"], [])
        self.assertEqual(len(captured["storage"]), 1)
        self.assertEqual(captured["storage"][0]["readingCount"], 14400)

    def test_A17_invalid_live_batch_emits_zero_aggregation_events(self) -> None:
        bad = _live_batch()
        bad[1]["watts"] = -50
        status, body = self._request_json("POST", "/readings?mode=live", bad)
        self.assertEqual(status, 400)
        self.assertEqual(body["status"], "rejected")
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"], [])
        self.assertEqual(captured["alert"], [])
        self.assertEqual(captured["storage"], [])

    def test_A18_historical_requests_between_live_requests_do_not_affect_totals(self) -> None:
        l1 = _live_batch(
            timestamp="2026-12-22T12:02:00Z",
            watts_map={"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 0},
        )
        h1 = [
            _single_reading("kettle", "2026-12-01T12:00:00Z", 2200, 0.1),
            _single_reading("washing_machine", "2026-12-01T12:00:00Z", 500, 0.1),
        ]
        l2 = _live_batch(
            timestamp="2026-12-22T12:04:00Z",
            watts_map={"fridge": 150, "aircon": 700, "lights": 80, "washing_machine": 0, "kettle": 0},
        )
        self.assertEqual(self._request_json("POST", "/readings?mode=live", l1)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=historical", h1)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=live", l2)[0], 200)

        captured = self._get_captured()
        self.assertEqual([e["payload"]["totalWatts"] for e in captured["dashboard"]], [1530, 930])
        self.assertEqual([e["payload"]["totalWatts"] for e in captured["alert"]], [1530, 930])
        self.assertEqual(len(captured["storage"]), 3)

    # ------------------------------------------------------------------
    # Internal contract tests (A19 - A24)
    # ------------------------------------------------------------------

    def _assert_internal_rejected(self, spec: dict[str, Any]) -> None:
        status, body = self._request_json("POST", "/__test/inject-live", spec)
        self.assertEqual((status, body), (202, {"injected": True}))
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"], [], "Malformed internal msg must not reach Live readings out")
        self.assertEqual(captured["alert"], [], "Malformed internal msg must not reach Alert processing out")
        self.assertEqual(len(captured["diagnostics"]), 1, "Expected one controlled diagnostic event")
        diag = captured["diagnostics"][0]
        self.assertEqual(diag.get("event"), "aggregation_contract_violation")
        self.assertTrue(diag.get("reason"))
        self.assertNotIn("readings", diag)

    def test_A19_reject_internal_historical_message(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch(),
            "mode": "historical",
            "readingCount": 5,
        })

    def test_A20_reject_incomplete_internal_batch(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch()[:4],
            "mode": "live",
            "readingCount": 4,
        })

    def test_A21_reject_inconsistent_timestamps(self) -> None:
        batch = _live_batch()
        batch[3]["timestamp"] = "2026-12-22T12:04:00Z"
        self._assert_internal_rejected({
            "payload": batch,
            "mode": "live",
            "readingCount": 5,
        })

    def test_A22_reject_invalid_internal_wattage(self) -> None:
        for bad_watts in (-10, "1300", None, True):
            with self.subTest(watts=bad_watts):
                self.assertEqual(self._request_json("POST", "/__test/reset", {})[0], 200)
                batch = _live_batch()
                batch[1]["watts"] = bad_watts
                self._assert_internal_rejected({
                    "payload": batch,
                    "mode": "live",
                    "readingCount": 5,
                })

    def test_A23_reject_incorrect_readingCount(self) -> None:
        self._assert_internal_rejected({
            "payload": _live_batch(),
            "mode": "live",
            "readingCount": 4,
        })

    def test_A24_reject_non_finite_aggregation_result(self) -> None:
        # Each individual reading is finite (1e308), but summing 5 overflows to Infinity.
        batch = _live_batch(
            watts_map={k: 1e308 for k in ("fridge", "aircon", "lights", "washing_machine", "kettle")}
        )
        self._assert_internal_rejected({
            "payload": batch,
            "mode": "live",
            "readingCount": 5,
        })

    # ------------------------------------------------------------------
    # Additional integration tests (A25 - A29)
    # ------------------------------------------------------------------

    def test_A25_replayed_live_batch_independently_aggregated(self) -> None:
        batch = _live_batch(timestamp="2026-12-22T12:02:00Z")
        self.assertEqual(self._request_json("POST", "/readings?mode=live", batch)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=live", batch)[0], 200)
        captured = self._get_captured()
        self.assertEqual(len(captured["dashboard"]), 2)
        self.assertEqual(len(captured["alert"]), 2)
        self.assertEqual(captured["dashboard"][0]["payload"], captured["dashboard"][1]["payload"])
        self.assertEqual(captured["dashboard"][1]["payload"]["totalWatts"], 3730)

    def test_A26_earlier_timestamp_after_later_timestamp_aggregated_unchanged(self) -> None:
        later = _live_batch(
            timestamp="2026-12-22T12:10:00Z",
            watts_map={"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 0},
        )
        earlier = _live_batch(
            timestamp="2026-12-22T12:04:00Z",
            watts_map={"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 2200},
        )
        self.assertEqual(self._request_json("POST", "/readings?mode=live", later)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=live", earlier)[0], 200)
        captured = self._get_captured()
        self.assertEqual(
            [(e["payload"]["timestamp"], e["payload"]["totalWatts"]) for e in captured["dashboard"]],
            [("2026-12-22T12:10:00Z", 1530), ("2026-12-22T12:04:00Z", 2430)],
        )
        self.assertEqual(
            [(e["payload"]["timestamp"], e["payload"]["totalWatts"]) for e in captured["alert"]],
            [("2026-12-22T12:10:00Z", 1530), ("2026-12-22T12:04:00Z", 2430)],
        )

    def test_A27_storage_output_remains_unchanged_with_aggregation_connected(self) -> None:
        hist = [_single_reading("fridge", "2026-12-21T00:00:00Z", 150, 0.0375)]
        live = _live_batch(timestamp="2026-12-22T12:02:00Z")
        self.assertEqual(self._request_json("POST", "/readings?mode=historical", hist)[0], 200)
        self.assertEqual(self._request_json("POST", "/readings?mode=live", live)[0], 200)
        captured = self._get_captured()
        self.assertEqual(len(captured["storage"]), 2)
        self.assertEqual(captured["storage"][0]["mode"], "historical")
        self.assertEqual(captured["storage"][0]["readingCount"], 1)
        self.assertEqual(captured["storage"][1]["mode"], "live")
        self.assertEqual(captured["storage"][1]["readingCount"], 5)
        self.assertEqual(captured["storage"][1]["first"], live[0])
        self.assertEqual(captured["storage"][1]["last"], live[-1])

    def test_A28_normal_simulated_household_peak_2430W(self) -> None:
        peak_batch = _live_batch(
            timestamp="2026-12-22T12:30:00Z",
            watts_map={"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 2200},
        )
        status, body = self._request_json("POST", "/readings?mode=live", peak_batch)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(captured["dashboard"][0]["payload"]["totalWatts"], 2430)
        self.assertEqual(captured["alert"][0]["payload"]["totalWatts"], 2430)

    def test_A29_realistic_14755_preload_daily_batches_then_one_live_batch(self) -> None:
        daily_batches = _generate_realistic_preload_daily_batches()
        self.assertEqual(len(daily_batches), 31)
        self.assertEqual(sum(len(b) for b in daily_batches), 14755)

        for batch in daily_batches:
            status, body = self._request_json("POST", "/readings?mode=historical", batch)
            self.assertEqual((status, body), (200, {"status": "accepted", "count": len(batch)}))

        mid = self._get_captured(wait_s=0.1)
        self.assertEqual(len(mid["storage"]), 31)
        self.assertEqual(sum(e["readingCount"] for e in mid["storage"]), 14755)
        self.assertEqual(mid["dashboard"], [])
        self.assertEqual(mid["alert"], [])

        # First live batch at 17:32 MYT (09:32 UTC)
        live_batch = _live_batch(
            timestamp="2026-12-22T09:32:00Z",
            watts_map={"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 2200},
        )
        status, body = self._request_json("POST", "/readings?mode=live", live_batch)
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))

        after = self._get_captured(wait_s=0.1)
        self.assertEqual(len(after["storage"]), 32)
        self.assertEqual(sum(e["readingCount"] for e in after["storage"]), 14760)
        self.assertEqual(len(after["dashboard"]), 1)
        self.assertEqual(len(after["alert"]), 1)
        self.assertEqual(after["dashboard"][0]["payload"]["timestamp"], "2026-12-22T09:32:00Z")
        self.assertEqual(after["dashboard"][0]["payload"]["totalWatts"], 2430)
        self.assertEqual(after["alert"][0]["payload"]["totalWatts"], 2430)


if __name__ == "__main__":
    unittest.main()
