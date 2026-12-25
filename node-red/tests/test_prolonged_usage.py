"""Automated integration tests for prolonged appliance usage detection.

Runs all five real Node-RED staging flows (``ingestion.json``, ``routing.json``,
``aggregation.json``, ``household_alerts.json``, and ``prolonged_usage.json``)
together inside an isolated temporary Node-RED runtime launched directly via
``node node_modules/node-red/red.js`` (no directory junctions or symlinks).

Run from repository root:
    python -m unittest node-red/tests/test_prolonged_usage.py -v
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
ROUTING_FLOW_PATH = NODE_RED_DIR / "flows" / "routing.json"
AGGREGATION_FLOW_PATH = NODE_RED_DIR / "flows" / "aggregation.json"
HOUSEHOLD_ALERTS_FLOW_PATH = NODE_RED_DIR / "flows" / "household_alerts.json"
PROLONGED_FLOW_PATH = NODE_RED_DIR / "flows" / "prolonged_usage.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _live_batch(
    timestamp: str,
    *,
    fridge: float = 0,
    aircon: float = 0,
    lights: float = 0,
    washing_machine: float = 0,
    kettle: float = 0,
) -> list[dict[str, Any]]:
    watts = {
        "fridge": fridge,
        "aircon": aircon,
        "lights": lights,
        "washing_machine": washing_machine,
        "kettle": kettle,
    }
    return [
        {
            "appliance": name,
            "timestamp": timestamp,
            "watts": watts[name],
            "energy_kwh": 0.01 if watts[name] > 0 else 0,
        }
        for name in ("fridge", "aircon", "lights", "washing_machine", "kettle")
    ]


def _build_prolonged_test_harness(
    prolonged_alerts_out_id: str,
    household_alerts_out_id: str,
    live_readings_out_id: str,
    storage_out_id: str,
    dur_input_id: str,
) -> list[dict[str, Any]]:
    """Build test-only receivers, config setter, and internal injector in temp runtime."""
    tab_id = "duration_test_harness_tab"

    def _alert_capture(bucket_key: str) -> str:
        return "\n".join([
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

    dash_capture_code = "\n".join([
        "const events = flow.get('dashboardEvents') || [];",
        "events.push({",
        "    timestamp: msg.payload && msg.payload.timestamp,",
        "    totalWatts: msg.payload && msg.payload.totalWatts",
        "});",
        "flow.set('dashboardEvents', events);",
        "return null;",
    ])

    storage_capture_code = "\n".join([
        "const events = flow.get('storageEvents') || [];",
        "events.push({ mode: msg.mode, readingCount: msg.readingCount });",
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
        "    prolonged: flow.get('prolongedEvents') || [],",
        "    household: flow.get('householdEvents') || [],",
        "    dashboard: flow.get('dashboardEvents') || [],",
        "    storage: flow.get('storageEvents') || [],",
        "    diagnostics: flow.get('diagEvents') || []",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('prolongedEvents', []);",
        "flow.set('householdEvents', []);",
        "flow.set('dashboardEvents', []);",
        "flow.set('storageEvents', []);",
        "flow.set('diagEvents', []);",
        "global.set('alertConfig', undefined);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    set_config_code = "\n".join([
        "const spec = msg.payload || {};",
        "if (spec.clear) { global.set('alertConfig', undefined); }",
        "else { global.set('alertConfig', spec.config); }",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { ok: true };",
        "return msg;",
    ])

    inject_snapshot_code = "\n".join([
        "const spec = msg.payload || {};",
        "const internalMsg = { payload: spec.payload };",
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
            "label": "Prolonged Usage Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers, config setter and internal injector.",
        },
        {
            "id": "duration_test_prolonged_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test prolonged alerts in",
            "links": [prolonged_alerts_out_id],
            "x": 150,
            "y": 80,
            "wires": [["duration_test_prolonged_capture"]],
        },
        {
            "id": "duration_test_prolonged_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture prolonged alert",
            "func": _alert_capture("prolongedEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "duration_test_household_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test household alerts in",
            "links": [household_alerts_out_id],
            "x": 150,
            "y": 140,
            "wires": [["duration_test_household_capture"]],
        },
        {
            "id": "duration_test_household_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture household alert",
            "func": _alert_capture("householdEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "duration_test_dash_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test dashboard in",
            "links": [live_readings_out_id],
            "x": 150,
            "y": 200,
            "wires": [["duration_test_dash_capture"]],
        },
        {
            "id": "duration_test_dash_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture dashboard snapshot",
            "func": dash_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "duration_test_storage_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test storage in",
            "links": [storage_out_id],
            "x": 150,
            "y": 260,
            "wires": [["duration_test_storage_capture"]],
        },
        {
            "id": "duration_test_storage_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture storage batch",
            "func": storage_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 260,
            "wires": [[]],
        },
        {
            "id": "duration_test_diag_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture prolonged diagnostic",
            "func": diag_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 320,
            "wires": [[]],
        },
        {
            "id": "duration_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 400,
            "wires": [["duration_test_get_fn"]],
        },
        {
            "id": "duration_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return captured events",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 400,
            "wires": [["duration_test_http_res"]],
        },
        {
            "id": "duration_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 460,
            "wires": [["duration_test_reset_fn"]],
        },
        {
            "id": "duration_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset test buckets and config",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 460,
            "wires": [["duration_test_http_res"]],
        },
        {
            "id": "duration_test_cfg_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/config",
            "url": "/__test/config",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 520,
            "wires": [["duration_test_cfg_fn"]],
        },
        {
            "id": "duration_test_cfg_fn",
            "type": "function",
            "z": tab_id,
            "name": "Set test alertConfig",
            "func": set_config_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 520,
            "wires": [["duration_test_http_res"]],
        },
        {
            "id": "duration_test_inject_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/inject-snapshot",
            "url": "/__test/inject-snapshot",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 160,
            "y": 580,
            "wires": [["duration_test_inject_fn"]],
        },
        {
            "id": "duration_test_inject_fn",
            "type": "function",
            "z": tab_id,
            "name": "Emit internal snapshot",
            "func": inject_snapshot_code,
            "outputs": 2,
            "noerr": 0,
            "libs": [],
            "x": 400,
            "y": 580,
            "wires": [["duration_test_http_res"], ["duration_test_inject_out"]],
        },
        {
            "id": "duration_test_inject_out",
            "type": "link out",
            "z": tab_id,
            "name": "Test internal inject out",
            "mode": "link",
            "links": [dur_input_id],
            "x": 640,
            "y": 600,
            "wires": [],
        },
        {
            "id": "duration_test_http_res",
            "type": "http response",
            "z": tab_id,
            "name": "Test HTTP response",
            "statusCode": "",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 660,
            "y": 460,
            "wires": [],
        },
    ]


class ProlongedUsageFlowTests(unittest.TestCase):
    """End-to-end tests running all five standalone Node-RED flows together."""

    temp_dir: Path
    port: int
    process: subprocess.Popen[str]
    log_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        for path in (
            INGESTION_FLOW_PATH,
            ROUTING_FLOW_PATH,
            AGGREGATION_FLOW_PATH,
            HOUSEHOLD_ALERTS_FLOW_PATH,
            PROLONGED_FLOW_PATH,
            NODE_RED_ENTRY,
        ):
            if not path.is_file():
                raise FileNotFoundError(f"Required file not found: {path}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="prolonged-usage-test-"))
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))
        aggregation_nodes = json.loads(AGGREGATION_FLOW_PATH.read_text(encoding="utf-8"))
        household_nodes = json.loads(HOUSEHOLD_ALERTS_FLOW_PATH.read_text(encoding="utf-8"))
        prolonged_nodes = json.loads(PROLONGED_FLOW_PATH.read_text(encoding="utf-8"))

        storage_out = next((n for n in routing_nodes if n.get("id") == "routing_storage_out"), None)
        live_readings_out = next(
            (n for n in aggregation_nodes if n.get("id") == "aggregation_live_readings_out"), None
        )
        household_out = next((n for n in household_nodes if n.get("id") == "household_alert_alerts_out"), None)
        dur_input = next(
            (n for n in prolonged_nodes if n.get("type") == "link in" and n.get("name") == "Prolonged usage input"),
            None,
        )
        prolonged_out = next(
            (n for n in prolonged_nodes if n.get("type") == "link out" and n.get("name") == "Prolonged alerts out"),
            None,
        )
        if not (storage_out and live_readings_out and household_out and dur_input and prolonged_out):
            raise AssertionError("Required Link nodes not found across standalone flow exports")

        storage_out["links"] = list(storage_out.get("links") or []) + ["duration_test_storage_in"]
        live_readings_out["links"] = list(live_readings_out.get("links") or []) + ["duration_test_dash_in"]
        household_out["links"] = list(household_out.get("links") or []) + ["duration_test_household_in"]
        prolonged_out["links"] = list(prolonged_out.get("links") or []) + ["duration_test_prolonged_in"]
        dur_input["links"] = list(dur_input.get("links") or []) + ["duration_test_inject_out"]

        eval_node = next((n for n in prolonged_nodes if n.get("id") == "duration_evaluate"), None)
        if eval_node and isinstance(eval_node.get("wires"), list) and len(eval_node["wires"]) >= 2:
            eval_node["wires"][1] = list(eval_node["wires"][1]) + ["duration_test_diag_capture"]

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + aggregation_nodes
            + household_nodes
            + prolonged_nodes
            + _build_prolonged_test_harness(
                prolonged_out["id"],
                household_out["id"],
                live_readings_out["id"],
                storage_out["id"],
                dur_input["id"],
            )
        )
        (cls.temp_dir / "flows.json").write_text(json.dumps(combined_flows, indent=4), encoding="utf-8")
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

    def _delete_node_context(self, node_id: str, key: str) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        conn.request("DELETE", f"/context/node/{node_id}/{key}")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertIn(resp.status, (204, 404))

    def setUp(self) -> None:
        self._delete_node_context("duration_evaluate", "prolongedUsageState")
        self._delete_node_context("household_alert_evaluate", "householdAlertState")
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

    def _post_live(self, timestamp: str, **watts: float) -> None:
        status, body = self._request_json("POST", "/readings?mode=live", _live_batch(timestamp, **watts))
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))

    def _set_config(self, config: Any = None, clear: bool = False) -> None:
        status, _ = self._request_json("POST", "/__test/config", {"config": config, "clear": clear})
        self.assertEqual(status, 200)

    def _get_captured(self, wait_s: float = 0.06) -> dict[str, list[dict[str, Any]]]:
        time.sleep(wait_s)
        status, body = self._request_json("GET", "/__test/events", timeout=20.0)
        self.assertEqual(status, 200)
        return body

    # ------------------------------------------------------------------
    # Air conditioner tests (D01 - D12)
    # ------------------------------------------------------------------

    def test_D01_aircon_initially_off_produces_no_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=0)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D02_aircon_first_positive_starts_monitoring_without_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D03_aircon_239_minutes_does_not_trigger(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T13:59:00Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D04_aircon_exactly_240_minutes_triggers_one_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["rule"], "aircon")
        self.assertEqual(events[0]["payload"]["state"], "active")
        self.assertEqual(events[0]["payload"]["timestamp"], "2026-12-22T14:00:00Z")
        self.assertIn("4 hours", events[0]["payload"]["message"])

    def test_D05_aircon_first_observed_above_240_minutes_triggers(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:15:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["rule"], "aircon")
        self.assertEqual(events[0]["payload"]["state"], "active")
        self.assertIn("4 hours 15 minutes", events[0]["payload"]["message"])

    def test_D06_aircon_continued_operation_suppresses_duplicates(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:02:00Z", aircon=700)
        self._post_live("2026-12-22T15:00:00Z", aircon=1300)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["state"], "active")

    def test_D07_aircon_1300W_to_700W_preserves_timer(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T11:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in events], [("aircon", "active")])

    def test_D08_aircon_700W_to_1300W_preserves_timer(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        self._post_live("2026-12-22T12:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=1300)
        events = self._get_captured()["prolonged"]
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in events], [("aircon", "active")])

    def test_D09_aircon_off_before_threshold_resets_timer(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T13:00:00Z", aircon=0)
        self._post_live("2026-12-22T13:10:00Z", aircon=1300)
        # Only 170 min since 13:10, even though 360 min since 10:00
        self._post_live("2026-12-22T16:00:00Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D10_aircon_off_after_warning_produces_recovery(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:30:00Z", aircon=0)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in events],
            [
                ("aircon", "active", "2026-12-22T14:00:00Z"),
                ("aircon", "recovered", "2026-12-22T14:30:00Z"),
            ],
        )

    def test_D11_aircon_repeated_off_suppresses_duplicate_recovery(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:30:00Z", aircon=0)
        self._post_live("2026-12-22T14:32:00Z", aircon=0)
        self._post_live("2026-12-22T14:34:00Z", aircon=0)
        events = self._get_captured()["prolonged"]
        self.assertEqual([e["payload"]["state"] for e in events], ["active", "recovered"])

    def test_D12_aircon_new_session_starts_independently(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:10:00Z", aircon=0)
        self._post_live("2026-12-22T15:00:00Z", aircon=1300)
        self._post_live("2026-12-22T18:59:00Z", aircon=700)
        self.assertEqual([e["payload"]["state"] for e in self._get_captured()["prolonged"]], ["active", "recovered"])
        self._post_live("2026-12-22T19:00:00Z", aircon=700)
        self.assertEqual(
            [e["payload"]["state"] for e in self._get_captured()["prolonged"]],
            ["active", "recovered", "active"],
        )

    # ------------------------------------------------------------------
    # Lights tests (D13 - D18)
    # ------------------------------------------------------------------

    def test_D13_lights_initially_off_produces_no_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=0)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D14_lights_179_minutes_does_not_trigger(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T12:59:00Z", lights=80)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D15_lights_exactly_180_minutes_triggers_one_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T13:00:00Z", lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["rule"], "lights")
        self.assertEqual(events[0]["payload"]["state"], "active")
        self.assertEqual(events[0]["payload"]["timestamp"], "2026-12-22T13:00:00Z")
        self.assertIn("3 hours", events[0]["payload"]["message"])

    def test_D16_lights_continued_operation_suppresses_duplicates(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T13:00:00Z", lights=80)
        self._post_live("2026-12-22T13:30:00Z", lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)

    def test_D17_lights_off_after_warning_produces_recovery(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T13:00:00Z", lights=80)
        self._post_live("2026-12-22T13:20:00Z", lights=0)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in events],
            [
                ("lights", "active", "2026-12-22T13:00:00Z"),
                ("lights", "recovered", "2026-12-22T13:20:00Z"),
            ],
        )

    def test_D18_lights_off_before_threshold_resets_timer(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T12:00:00Z", lights=0)
        self._post_live("2026-12-22T12:05:00Z", lights=80)
        self._post_live("2026-12-22T15:00:00Z", lights=80)  # 175 min since 12:05
        self.assertEqual(self._get_captured()["prolonged"], [])

    # ------------------------------------------------------------------
    # Independent appliance tests (D19 - D25)
    # ------------------------------------------------------------------

    def test_D19_aircon_and_lights_track_different_start_times(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=0)
        self._post_live("2026-12-22T11:30:00Z", aircon=700, lights=80)
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)  # aircon 240m, lights 150m
        self._post_live("2026-12-22T14:30:00Z", aircon=700, lights=80)  # lights 180m
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in events],
            [
                ("aircon", "active", "2026-12-22T14:00:00Z"),
                ("lights", "active", "2026-12-22T14:30:00Z"),
            ],
        )

    def test_D20_lights_warning_does_not_interrupt_aircon_monitoring(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T13:00:00Z", aircon=700, lights=80)  # lights triggers
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)  # aircon triggers
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("lights", "active"), ("aircon", "active")],
        )

    def test_D21_aircon_recovery_does_not_reset_lights(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=0)
        self._post_live("2026-12-22T12:00:00Z", aircon=700, lights=80)
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)  # aircon active
        self._post_live("2026-12-22T14:15:00Z", aircon=0, lights=80)    # aircon recovers; lights at 135m
        self._post_live("2026-12-22T15:00:00Z", aircon=0, lights=80)    # lights hits 180m!
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("aircon", "active"), ("aircon", "recovered"), ("lights", "active")],
        )

    def test_D22_both_appliances_trigger_during_one_snapshot_deterministically(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=0)
        self._post_live("2026-12-22T11:00:00Z", aircon=700, lights=80)
        # At 14:00: aircon = 240m AND lights = 180m simultaneously!
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in events],
            [
                ("aircon", "active", "2026-12-22T14:00:00Z"),
                ("lights", "active", "2026-12-22T14:00:00Z"),
            ],
        )

    def test_D23_both_appliances_recover_during_one_snapshot_deterministically(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)  # both active
        self._post_live("2026-12-22T14:30:00Z", aircon=0, lights=0)     # both recover simultaneously
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("aircon", "active"), ("lights", "active"), ("aircon", "recovered"), ("lights", "recovered")],
        )

    def test_D24_one_appliance_triggers_while_other_recovers(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T13:00:00Z", aircon=700, lights=80)  # lights active
        # At 14:00: aircon hits 240m (active) AND lights switches off (recovered) simultaneously!
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=0)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in events],
            [
                ("lights", "active", "2026-12-22T13:00:00Z"),
                ("aircon", "active", "2026-12-22T14:00:00Z"),
                ("lights", "recovered", "2026-12-22T14:00:00Z"),
            ],
        )

    def test_D25_excluded_appliances_never_generate_duration_alerts(self) -> None:
        self._post_live("2026-12-22T00:00:00Z", fridge=150, washing_machine=500, kettle=2200)
        self._post_live("2026-12-22T12:00:00Z", fridge=150, washing_machine=500, kettle=2200)
        self._post_live("2026-12-22T13:00:00Z", fridge=0, washing_machine=0, kettle=0)
        self.assertEqual(self._get_captured()["prolonged"], [])

    # ------------------------------------------------------------------
    # Replay and temporal tests (D26 - D33)
    # ------------------------------------------------------------------

    def test_D26_duplicate_timestamp_cannot_reset_active_session(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T12:00:00Z", aircon=700)
        # Duplicate timestamp with aircon=0 (including equivalent .000Z) must be ignored
        self._post_live("2026-12-22T12:00:00Z", aircon=0)
        self._post_live("2026-12-22T12:00:00.000Z", aircon=0)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in events], [("aircon", "active")])

    def test_D27_older_reading_cannot_generate_warning(self) -> None:
        self._post_live("2026-12-22T14:00:00Z", aircon=1300)
        # Older timestamp before 14:00 must be ignored
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:05:00Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D28_older_off_reading_cannot_clear_active_warning(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)  # active
        self._post_live("2026-12-22T12:00:00Z", aircon=0)    # older OFF ignored
        self.assertEqual([e["payload"]["state"] for e in self._get_captured()["prolonged"]], ["active"])
        self._post_live("2026-12-22T14:10:00Z", aircon=0)    # newer OFF recovers
        self.assertEqual([e["payload"]["state"] for e in self._get_captured()["prolonged"]], ["active", "recovered"])

    def test_D29_rapid_chronological_replay_preserves_transitions(self) -> None:
        for ts, ac, lt in (
            ("2026-12-22T10:00:00Z", 1300, 80),
            ("2026-12-22T13:00:00Z", 700, 80),
            ("2026-12-22T14:00:00Z", 700, 80),
            ("2026-12-22T14:10:00Z", 0, 0),
        ):
            self._post_live(ts, aircon=ac, lights=lt)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("lights", "active"), ("aircon", "active"), ("aircon", "recovered"), ("lights", "recovered")],
        )

    def test_D30_fractional_second_boundaries_evaluated_correctly(self) -> None:
        self._post_live("2026-12-22T10:00:00.500Z", aircon=1300)
        # 1 microsecond shy of 240 minutes must NOT trigger
        self._post_live("2026-12-22T14:00:00.499999Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])
        # Exact 240 minutes to the microsecond MUST trigger
        self._post_live("2026-12-22T14:00:00.500Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["timestamp"], "2026-12-22T14:00:00.500Z")

    def test_D31_duration_across_simulated_midnight_remains_correct(self) -> None:
        self._post_live("2026-12-22T22:00:00Z", aircon=1300)
        self._post_live("2026-12-23T01:59:00Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])
        self._post_live("2026-12-23T02:00:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["timestamp"], "2026-12-23T02:00:00Z")

    def test_D32_historical_data_cannot_initialise_sessions(self) -> None:
        s, _ = self._request_json(
            "POST", "/readings?mode=historical", _live_batch("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        )
        self.assertEqual(s, 200)
        # Live starts at 14:00; since historical did not start timers, 14:00 is elapsed=0
        self._post_live("2026-12-22T14:00:00Z", aircon=1300, lights=80)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D33_historical_data_cannot_reset_live_sessions(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        s, _ = self._request_json(
            "POST", "/readings?mode=historical", _live_batch("2026-12-22T12:00:00Z", aircon=0)
        )
        self.assertEqual(s, 200)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in events], [("aircon", "active")])

    # ------------------------------------------------------------------
    # Configuration and validation tests (D34 - D41)
    # ------------------------------------------------------------------

    def test_D34_missing_configuration_applies_default_durations(self) -> None:
        self._set_config(clear=True)
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T12:59:00Z", aircon=700, lights=80)
        self.assertEqual(self._get_captured()["prolonged"], [])
        self._post_live("2026-12-22T13:00:00Z", aircon=700, lights=80)
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("lights", "active"), ("aircon", "active")],
        )

    def test_D35_invalid_configured_duration_falls_back_safely(self) -> None:
        # Invalid airconDurationMin falls back to 240 while valid lightsDurationMin=60 still works
        self._set_config({"airconDurationMin": -10, "lightsDurationMin": 60})
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T11:00:00Z", aircon=700, lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in events], [("lights", "active")])

        # Invalid lightsDurationMin falls back to 180
        self.setUp()
        self._set_config({"airconDurationMin": "bad", "lightsDurationMin": 0})
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T12:59:00Z", aircon=700, lights=80)
        self.assertEqual(self._get_captured()["prolonged"], [])

    def test_D36_custom_aircon_duration_respected(self) -> None:
        # Non-whole hours: 90 minutes = 1 hour 30 minutes
        self._set_config({"airconDurationMin": 90})
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T11:29:00Z", aircon=700)
        self.assertEqual(self._get_captured()["prolonged"], [])
        self._post_live("2026-12-22T11:30:00Z", aircon=700)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["rule"], "aircon")
        self.assertIn("1 hour 30 minutes", events[0]["payload"]["message"])

    def test_D37_custom_lights_duration_respected(self) -> None:
        self._set_config({"lightsDurationMin": 45})
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        self._post_live("2026-12-22T10:44:00Z", lights=80)
        self.assertEqual(self._get_captured()["prolonged"], [])
        self._post_live("2026-12-22T10:45:00Z", lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["payload"]["rule"], "lights")
        self.assertIn("45 minutes", events[0]["payload"]["message"])

    def test_D38_missing_monitored_appliance_cannot_corrupt_state(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        bad_readings = _live_batch("2026-12-22T12:00:00Z", aircon=0, lights=0)
        bad_readings[1]["appliance"] = "fridge"  # duplicate fridge, missing aircon
        s, _ = self._request_json(
            "POST",
            "/__test/inject-snapshot",
            {"payload": {"timestamp": "2026-12-22T12:00:00Z", "readings": bad_readings, "totalWatts": 0}},
        )
        self.assertEqual(s, 202)
        self.assertEqual(len(self._get_captured()["diagnostics"]), 1)
        # Valid session from 10:00 must still be intact
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("aircon", "active"), ("lights", "active")],
        )

    def test_D39_invalid_monitored_wattage_cannot_corrupt_state(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        bad_readings = _live_batch("2026-12-22T12:00:00Z", aircon=0)
        bad_readings[1]["watts"] = -100
        s, _ = self._request_json(
            "POST",
            "/__test/inject-snapshot",
            {"payload": {"timestamp": "2026-12-22T12:00:00Z", "readings": bad_readings, "totalWatts": 0}},
        )
        self.assertEqual(s, 202)
        self.assertEqual(len(self._get_captured()["diagnostics"]), 1)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self.assertEqual(len(self._get_captured()["prolonged"]), 1)

    def test_D40_invalid_timestamp_cannot_advance_state(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        bad_readings = _live_batch("2026-02-30T15:00:00Z", aircon=0)
        s, _ = self._request_json(
            "POST",
            "/__test/inject-snapshot",
            {"payload": {"timestamp": "2026-02-30T15:00:00Z", "readings": bad_readings, "totalWatts": 0}},
        )
        self.assertEqual(s, 202)
        self.assertEqual(len(self._get_captured()["diagnostics"]), 1)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self.assertEqual(len(self._get_captured()["prolonged"]), 1)

    def test_D41_malformed_input_cannot_partially_update_either_appliance(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        # Aircon reading is valid OFF, but lights reading has mismatched timestamp -> MUST reject atomically!
        bad_readings = _live_batch("2026-12-22T12:00:00Z", aircon=0, lights=80)
        bad_readings[2]["timestamp"] = "2026-12-22T12:05:00Z"
        s, _ = self._request_json(
            "POST",
            "/__test/inject-snapshot",
            {"payload": {"timestamp": "2026-12-22T12:00:00Z", "readings": bad_readings, "totalWatts": 80}},
        )
        self.assertEqual(s, 202)
        self.assertEqual(len(self._get_captured()["diagnostics"]), 1)
        # Both aircon (must NOT have been reset to OFF!) and lights trigger at 14:00
        self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)
        events = self._get_captured()["prolonged"]
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"]) for e in events],
            [("aircon", "active"), ("lights", "active")],
        )

    # ------------------------------------------------------------------
    # Integration tests (D42 - D45)
    # ------------------------------------------------------------------

    def test_D42_household_power_monitoring_continues_independently(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", fridge=150, aircon=0, lights=80, kettle=2200)  # 2430 W
        self._post_live("2026-12-22T10:02:00Z", fridge=150, aircon=0, lights=80, kettle=0)     # 230 W
        captured = self._get_captured()
        self.assertEqual([e["payload"]["state"] for e in captured["household"]], ["active", "recovered"])
        self.assertEqual(captured["prolonged"], [])

    def test_D43_storage_and_dashboard_aggregation_remain_unaffected(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        self._post_live("2026-12-22T13:00:00Z", aircon=700, lights=80)
        captured = self._get_captured()
        self.assertEqual([d["totalWatts"] for d in captured["dashboard"]], [1380, 780])
        self.assertEqual(len(captured["storage"]), 2)

    def test_D44_simultaneous_household_and_prolonged_alerts_work(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, lights=80)
        # At 13:00: lights hits 180m AND kettle brings totalWatts to 2980 W > 2000 W!
        self._post_live("2026-12-22T13:00:00Z", aircon=700, lights=80, kettle=2200)
        captured = self._get_captured()
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in captured["household"]], [("household", "active")])
        self.assertEqual([(e["payload"]["rule"], e["payload"]["state"]) for e in captured["prolonged"]], [("lights", "active")])

    def test_D45_notification_payload_follows_agreed_four_field_contract(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=1300)
        self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self._post_live("2026-12-22T14:30:00Z", aircon=0)
        events = self._get_captured()["prolonged"]
        self.assertEqual(len(events), 2)
        for ev in events:
            self.assertEqual(set(ev["payloadKeys"]), {"rule", "state", "timestamp", "message"})
            self.assertFalse(ev["hasReq"])
            self.assertFalse(ev["hasRes"])
            self.assertFalse(ev["hasHeaders"])
            self.assertFalse(ev["hasCookies"])
            self.assertNotIn("startTimestamp", ev["payload"])
            self.assertNotIn("alertActive", ev["payload"])

    # ------------------------------------------------------------------
    # Presentation demonstration (D46)
    # ------------------------------------------------------------------

    def test_D46_presentation_demonstration_sequence(self) -> None:
        # MYT (UTC+8) -> UTC: 18:00 MYT = 10:00Z .. 23:00 MYT = 15:00Z
        sequence = [
            ("2026-12-22T10:00:00Z", 1300, 80),  # 18:00 MYT
            ("2026-12-22T11:00:00Z", 700, 80),   # 19:00 MYT
            ("2026-12-22T12:00:00Z", 1300, 80),  # 20:00 MYT
            ("2026-12-22T13:00:00Z", 700, 80),   # 21:00 MYT -> lights active (3 hours)
            ("2026-12-22T14:00:00Z", 700, 80),   # 22:00 MYT -> aircon active (4 hours)
            ("2026-12-22T14:30:00Z", 0, 80),     # 22:30 MYT -> aircon recovered
            ("2026-12-22T15:00:00Z", 0, 0),      # 23:00 MYT -> lights recovered
        ]
        for ts, ac, lt in sequence:
            self._post_live(ts, aircon=ac, lights=lt)

        captured = self._get_captured()
        prolonged = captured["prolonged"]
        self.assertEqual(len(prolonged), 4)
        self.assertEqual(
            [(e["payload"]["rule"], e["payload"]["state"], e["payload"]["timestamp"]) for e in prolonged],
            [
                ("lights", "active", "2026-12-22T13:00:00Z"),
                ("aircon", "active", "2026-12-22T14:00:00Z"),
                ("aircon", "recovered", "2026-12-22T14:30:00Z"),
                ("lights", "recovered", "2026-12-22T15:00:00Z"),
            ],
        )
        self.assertIn("3 hours", prolonged[0]["payload"]["message"])
        self.assertIn("4 hours", prolonged[1]["payload"]["message"])

        # All 7 snapshots still reach dashboard aggregation and storage
        self.assertEqual(
            [d["totalWatts"] for d in captured["dashboard"]],
            [1380, 780, 1380, 780, 780, 80, 0],
        )
        self.assertEqual(len(captured["storage"]), 7)


if __name__ == "__main__":
    unittest.main()
