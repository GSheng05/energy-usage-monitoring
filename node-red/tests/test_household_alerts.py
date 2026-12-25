"""Automated integration tests for the stateful household power alert engine and hysteresis.

Runs all four real Node-RED staging flows (``ingestion.json``, ``routing.json``,
``aggregation.json``, and ``household_alerts.json``) together inside an isolated
temporary Node-RED runtime launched directly via ``node node_modules/node-red/red.js``
(no directory junctions, symlinks, or administrative privileges required).

Run from repository root:
    python -m unittest node-red/tests/test_household_alerts.py -v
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
ALERTS_FLOW_PATH = NODE_RED_DIR / "flows" / "household_alerts.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _batch_for_total(
    total_watts: float,
    timestamp: str = "2026-12-22T12:02:00Z",
) -> list[dict[str, Any]]:
    """Construct a valid 5-appliance live batch whose watts sum cleanly to total_watts."""
    if total_watts == 0:
        watts = {"fridge": 0, "aircon": 0, "lights": 0, "washing_machine": 0, "kettle": 0}
    elif total_watts == 2430:
        watts = {"fridge": 150, "aircon": 0, "lights": 80, "washing_machine": 0, "kettle": 2200}
    elif total_watts == 3730:
        watts = {"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 2200}
    else:
        watts = {
            "fridge": 0,
            "aircon": total_watts,
            "lights": 0,
            "washing_machine": 0,
            "kettle": 0,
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


def _build_alerts_test_harness(
    alerts_out_id: str,
    live_readings_out_id: str,
    storage_out_id: str,
    hal_input_id: str,
) -> list[dict[str, Any]]:
    """Build test-only receivers, config setter, and internal injector in temp runtime."""
    tab_id = "household_alert_test_harness_tab"

    alert_capture_code = "\n".join([
        "const events = flow.get('alertEvents') || [];",
        "events.push({",
        "    keys: Object.keys(msg),",
        "    payloadKeys: msg.payload && typeof msg.payload === 'object' ? Object.keys(msg.payload) : [],",
        "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
        "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
        "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
        "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
        "    payload: msg.payload",
        "});",
        "flow.set('alertEvents', events);",
        "return null;",
    ])

    dash_capture_code = "\n".join([
        "const events = flow.get('dashboardEvents') || [];",
        "events.push({",
        "    timestamp: msg.payload && msg.payload.timestamp,",
        "    totalWatts: msg.payload && msg.payload.totalWatts,",
        "    readingsCount: msg.payload && Array.isArray(msg.payload.readings) ? msg.payload.readings.length : null",
        "});",
        "flow.set('dashboardEvents', events);",
        "return null;",
    ])

    storage_capture_code = "\n".join([
        "const events = flow.get('storageEvents') || [];",
        "events.push({",
        "    mode: msg.mode,",
        "    readingCount: msg.readingCount",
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
        "    alerts: flow.get('alertEvents') || [],",
        "    dashboard: flow.get('dashboardEvents') || [],",
        "    storage: flow.get('storageEvents') || [],",
        "    diagnostics: flow.get('diagEvents') || []",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('alertEvents', []);",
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
        "if (spec.clear) {",
        "    global.set('alertConfig', undefined);",
        "} else {",
        "    global.set('alertConfig', spec.config);",
        "}",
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
            "label": "Household Alerts Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers, config setter and internal injector.",
        },
        {
            "id": "household_alert_test_alerts_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test alerts in",
            "links": [alerts_out_id],
            "x": 140,
            "y": 80,
            "wires": [["household_alert_test_alerts_capture"]],
        },
        {
            "id": "household_alert_test_alerts_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture alert notification",
            "func": alert_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "household_alert_test_dash_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test dashboard in",
            "links": [live_readings_out_id],
            "x": 140,
            "y": 140,
            "wires": [["household_alert_test_dash_capture"]],
        },
        {
            "id": "household_alert_test_dash_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture dashboard snapshot",
            "func": dash_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "household_alert_test_storage_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test storage in",
            "links": [storage_out_id],
            "x": 140,
            "y": 200,
            "wires": [["household_alert_test_storage_capture"]],
        },
        {
            "id": "household_alert_test_storage_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture storage batch",
            "func": storage_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "household_alert_test_diag_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture alert diagnostic",
            "func": diag_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 260,
            "wires": [[]],
        },
        {
            "id": "household_alert_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 340,
            "wires": [["household_alert_test_get_fn"]],
        },
        {
            "id": "household_alert_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return captured events",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 340,
            "wires": [["household_alert_test_http_res"]],
        },
        {
            "id": "household_alert_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 400,
            "wires": [["household_alert_test_reset_fn"]],
        },
        {
            "id": "household_alert_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset test buckets and config",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 400,
            "wires": [["household_alert_test_http_res"]],
        },
        {
            "id": "household_alert_test_cfg_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/config",
            "url": "/__test/config",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 140,
            "y": 460,
            "wires": [["household_alert_test_cfg_fn"]],
        },
        {
            "id": "household_alert_test_cfg_fn",
            "type": "function",
            "z": tab_id,
            "name": "Set test alertConfig",
            "func": set_config_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 380,
            "y": 460,
            "wires": [["household_alert_test_http_res"]],
        },
        {
            "id": "household_alert_test_inject_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/inject-snapshot",
            "url": "/__test/inject-snapshot",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 160,
            "y": 520,
            "wires": [["household_alert_test_inject_fn"]],
        },
        {
            "id": "household_alert_test_inject_fn",
            "type": "function",
            "z": tab_id,
            "name": "Emit internal snapshot",
            "func": inject_snapshot_code,
            "outputs": 2,
            "noerr": 0,
            "libs": [],
            "x": 390,
            "y": 520,
            "wires": [["household_alert_test_http_res"], ["household_alert_test_inject_out"]],
        },
        {
            "id": "household_alert_test_inject_out",
            "type": "link out",
            "z": tab_id,
            "name": "Test internal inject out",
            "mode": "link",
            "links": [hal_input_id],
            "x": 620,
            "y": 540,
            "wires": [],
        },
        {
            "id": "household_alert_test_http_res",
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


class HouseholdAlertFlowTests(unittest.TestCase):
    """End-to-end tests running ingestion + routing + aggregation + household alerts."""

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
            ALERTS_FLOW_PATH,
            NODE_RED_ENTRY,
        ):
            if not path.is_file():
                raise FileNotFoundError(f"Required file not found: {path}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="household-alerts-test-"))
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))
        aggregation_nodes = json.loads(AGGREGATION_FLOW_PATH.read_text(encoding="utf-8"))
        alert_nodes = json.loads(ALERTS_FLOW_PATH.read_text(encoding="utf-8"))

        storage_out = next((n for n in routing_nodes if n.get("id") == "routing_storage_out"), None)
        live_readings_out = next(
            (n for n in aggregation_nodes if n.get("id") == "aggregation_live_readings_out"), None
        )
        hal_input = next(
            (n for n in alert_nodes if n.get("type") == "link in" and n.get("name") == "Household alert input"),
            None,
        )
        alerts_out = next(
            (n for n in alert_nodes if n.get("type") == "link out" and n.get("name") == "Alerts out"),
            None,
        )
        if not (storage_out and live_readings_out and hal_input and alerts_out):
            raise AssertionError("Required Link nodes not found across standalone flow exports")

        # Wire test-only receivers solely inside the temporary combined runtime flows.json
        storage_out["links"] = list(storage_out.get("links") or []) + ["household_alert_test_storage_in"]
        live_readings_out["links"] = list(live_readings_out.get("links") or []) + ["household_alert_test_dash_in"]
        alerts_out["links"] = list(alerts_out.get("links") or []) + ["household_alert_test_alerts_in"]
        hal_input["links"] = list(hal_input.get("links") or []) + ["household_alert_test_inject_out"]

        eval_node = next((n for n in alert_nodes if n.get("id") == "household_alert_evaluate"), None)
        if eval_node and isinstance(eval_node.get("wires"), list) and len(eval_node["wires"]) >= 2:
            eval_node["wires"][1] = list(eval_node["wires"][1]) + ["household_alert_test_diag_capture"]

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + aggregation_nodes
            + alert_nodes
            + _build_alerts_test_harness(
                alerts_out["id"],
                live_readings_out["id"],
                storage_out["id"],
                hal_input["id"],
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

    def setUp(self) -> None:
        # Reset private node context via Node-RED's built-in Admin Context API (no production reset endpoint)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        conn.request("DELETE", "/context/node/household_alert_evaluate/householdAlertState")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertIn(resp.status, (204, 404))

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

    def _post_live(self, total_watts: float, timestamp: str) -> None:
        status, body = self._request_json(
            "POST", "/readings?mode=live", _batch_for_total(total_watts, timestamp)
        )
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
    # Basic threshold tests (H01 - H07)
    # ------------------------------------------------------------------

    def test_H01_initial_normal_reading_emits_no_warning(self) -> None:
        self._post_live(1500, "2026-12-22T12:02:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])

    def test_H02_exactly_2000W_emits_no_initial_warning(self) -> None:
        self._post_live(2000, "2026-12-22T12:02:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])

    def test_H03_2000_01W_triggers_warning(self) -> None:
        self._post_live(2000.01, "2026-12-22T12:02:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["rule"], "household")
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertEqual(alerts[0]["payload"]["timestamp"], "2026-12-22T12:02:00Z")

    def test_H04_2430W_triggers_warning(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertIn("2430 W", alerts[0]["payload"]["message"])

    def test_H05_3730W_triggers_warning(self) -> None:
        self._post_live(3730, "2026-12-22T12:02:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertIn("3730 W", alerts[0]["payload"]["message"])

    def test_H06_repeated_high_readings_emit_only_one_warning(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(2500, "2026-12-22T12:04:00Z")
        self._post_live(3730, "2026-12-22T12:06:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertEqual(alerts[0]["payload"]["timestamp"], "2026-12-22T12:02:00Z")

    def test_H07_normal_readings_without_warning_emit_no_recovery(self) -> None:
        self._post_live(1500, "2026-12-22T12:02:00Z")
        self._post_live(1000, "2026-12-22T12:04:00Z")
        self._post_live(0, "2026-12-22T12:06:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])

    # ------------------------------------------------------------------
    # Hysteresis tests (H08 - H15)
    # ------------------------------------------------------------------

    def test_H08_active_remains_active_at_1950W(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1950, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active"])

    def test_H09_active_remains_active_at_2000W(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(2000, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active"])

    def test_H10_active_remains_active_at_1800_01W(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1800.01, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active"])

    def test_H11_exactly_1800W_triggers_recovery(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1800, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered"])
        self.assertEqual(alerts[1]["payload"]["timestamp"], "2026-12-22T12:04:00Z")

    def test_H12_below_1800W_triggers_recovery(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1799, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered"])

    def test_H13_sustained_normal_after_recovery_emits_one_recovery_only(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1800, "2026-12-22T12:04:00Z")
        self._post_live(1500, "2026-12-22T12:06:00Z")
        self._post_live(1000, "2026-12-22T12:08:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered"])

    def test_H14_subsequent_independent_high_power_triggers_again(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1800, "2026-12-22T12:04:00Z")
        self._post_live(2430, "2026-12-22T12:06:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered", "active"])
        self.assertEqual(alerts[2]["payload"]["timestamp"], "2026-12-22T12:06:00Z")

    def test_H15_fluctuations_around_2000W_do_not_cause_spam(self) -> None:
        seq = [
            (2430, "2026-12-22T12:02:00Z"),
            (1950, "2026-12-22T12:04:00Z"),
            (2050, "2026-12-22T12:06:00Z"),
            (1850, "2026-12-22T12:08:00Z"),
            (2200, "2026-12-22T12:10:00Z"),
            (1800.01, "2026-12-22T12:12:00Z"),
            (2100, "2026-12-22T12:14:00Z"),
        ]
        for w, ts in seq:
            self._post_live(w, ts)
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active"])

    # ------------------------------------------------------------------
    # Replay protection tests (H16 - H23)
    # ------------------------------------------------------------------

    def test_H16_duplicate_high_timestamp_emits_no_duplicate_warning(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(2430, "2026-12-22T12:02:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["state"], "active")

    def test_H17_duplicate_timestamp_with_different_power_cannot_alter_state(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        # Same timestamp with low power must be ignored and leave alert ACTIVE
        self._post_live(1500, "2026-12-22T12:02:00Z")
        alerts_mid = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts_mid], ["active"])
        # Newer low reading should now trigger the single recovery
        self._post_live(1500, "2026-12-22T12:04:00Z")
        alerts_after = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts_after], ["active", "recovered"])

    def test_H18_older_high_power_reading_cannot_trigger_warning(self) -> None:
        self._post_live(1500, "2026-12-22T12:06:00Z")
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])

    def test_H19_older_low_power_reading_cannot_cause_recovery(self) -> None:
        self._post_live(2430, "2026-12-22T12:06:00Z")
        self._post_live(1500, "2026-12-22T12:02:00Z")
        alerts_mid = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts_mid], ["active"])
        self._post_live(1500, "2026-12-22T12:08:00Z")
        alerts_after = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts_after], ["active", "recovered"])

    def test_H20_newer_normal_readings_advance_last_evaluated_timestamp(self) -> None:
        self._post_live(1500, "2026-12-22T12:02:00Z")
        self._post_live(1600, "2026-12-22T12:06:00Z")
        # T2 lies between T1 and T3; must be ignored because T3 advanced watermark
        self._post_live(2430, "2026-12-22T12:04:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])

    def test_H21_rapid_chronological_queued_readings_preserve_valid_transitions(self) -> None:
        seq = [
            (1500, "2026-12-22T12:02:00Z"),
            (2430, "2026-12-22T12:04:00Z"),
            (1800, "2026-12-22T12:06:00Z"),
            (2500, "2026-12-22T12:08:00Z"),
            (1200, "2026-12-22T12:10:00Z"),
        ]
        for w, ts in seq:
            self._post_live(w, ts)
        alerts = self._get_captured()["alerts"]
        self.assertEqual(
            [(a["payload"]["state"], a["payload"]["timestamp"]) for a in alerts],
            [
                ("active", "2026-12-22T12:04:00Z"),
                ("recovered", "2026-12-22T12:06:00Z"),
                ("active", "2026-12-22T12:08:00Z"),
                ("recovered", "2026-12-22T12:10:00Z"),
            ],
        )

    def test_H22_fractional_second_timestamps_compared_correctly(self) -> None:
        self._post_live(1500, "2026-12-22T12:02:00.100Z")
        self._post_live(2430, "2026-12-22T12:02:00.200Z")
        # Earlier fractional instant must be ignored
        self._post_live(1000, "2026-12-22T12:02:00.150Z")
        # Sub-millisecond newer instant must be recognized and recover
        self._post_live(1000, "2026-12-22T12:02:00.200001Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(
            [(a["payload"]["state"], a["payload"]["timestamp"]) for a in alerts],
            [
                ("active", "2026-12-22T12:02:00.200Z"),
                ("recovered", "2026-12-22T12:02:00.200001Z"),
            ],
        )

    def test_H23_equivalent_timestamp_representations_treated_as_same_instant(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        # Equivalent instants with trailing fractional zeros must be ignored
        self._post_live(1000, "2026-12-22T12:02:00.000Z")
        self._post_live(1000, "2026-12-22T12:02:00.000000Z")
        self.assertEqual([a["payload"]["state"] for a in self._get_captured()["alerts"]], ["active"])
        # Advance to .5Z, then confirm .500Z is treated as identical instant
        self._post_live(1500, "2026-12-22T12:02:00.5Z")
        self._post_live(3000, "2026-12-22T12:02:00.500Z")
        self.assertEqual(
            [a["payload"]["state"] for a in self._get_captured()["alerts"]],
            ["active", "recovered"],
        )

    # ------------------------------------------------------------------
    # Integration tests (H24 - H33)
    # ------------------------------------------------------------------

    def test_H24_historical_data_produces_no_alerts(self) -> None:
        status, body = self._request_json(
            "POST",
            "/readings?mode=historical",
            _batch_for_total(3730, "2026-12-22T12:02:00Z"),
        )
        self.assertEqual((status, body), (200, {"status": "accepted", "count": 5}))
        captured = self._get_captured()
        self.assertEqual(captured["alerts"], [])
        self.assertEqual(len(captured["storage"]), 1)

    def test_H25_historical_data_cannot_recover_active_warning(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        status, _ = self._request_json(
            "POST",
            "/readings?mode=historical",
            _batch_for_total(0, "2026-12-22T12:10:00Z"),
        )
        self.assertEqual(status, 200)
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active"])

    def test_H26_invalid_http_readings_cannot_alter_alert_state(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        bad = _batch_for_total(1000, "2026-12-22T12:10:00Z")
        bad[0]["watts"] = -5
        status, _ = self._request_json("POST", "/readings?mode=live", bad)
        self.assertEqual(status, 400)
        # Alert stays active, and timestamp 12:10 must NOT have been recorded as evaluated
        self._post_live(1500, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered"])

    def test_H27_invalid_internal_input_cannot_alter_alert_state(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        bad_payloads: list[Any] = [
            "not-an-object",
            {"timestamp": "2026-02-30T12:04:00Z", "readings": _batch_for_total(1000), "totalWatts": 1000},
            {"timestamp": "2026-12-22T12:10:00Z", "readings": _batch_for_total(1000), "totalWatts": -1},
            {"timestamp": "2026-12-22T12:10:00Z", "readings": _batch_for_total(1000)[:4], "totalWatts": 1000},
        ]
        for bp in bad_payloads:
            s, _ = self._request_json("POST", "/__test/inject-snapshot", {"payload": bp})
            self.assertEqual(s, 202)
        captured_mid = self._get_captured()
        self.assertEqual([a["payload"]["state"] for a in captured_mid["alerts"]], ["active"])
        self.assertEqual(len(captured_mid["diagnostics"]), len(bad_payloads))
        # Ensure invalid internal inputs did not advance timestamp past 12:02
        self._post_live(1500, "2026-12-22T12:04:00Z")
        self.assertEqual(
            [a["payload"]["state"] for a in self._get_captured()["alerts"]],
            ["active", "recovered"],
        )

    def test_H28_dashboard_aggregation_remains_available_independently(self) -> None:
        self._post_live(1500, "2026-12-22T12:02:00Z")
        self._post_live(2430, "2026-12-22T12:04:00Z")
        captured = self._get_captured()
        self.assertEqual(len(captured["alerts"]), 1)
        self.assertEqual([d["totalWatts"] for d in captured["dashboard"]], [1500, 2430])

    def test_H29_storage_routing_remains_unaffected(self) -> None:
        self._request_json(
            "POST", "/readings?mode=historical", _batch_for_total(1500, "2026-12-21T00:00:00Z")
        )
        self._post_live(2430, "2026-12-22T12:02:00Z")
        captured = self._get_captured()
        self.assertEqual(
            [(s["mode"], s["readingCount"]) for s in captured["storage"]],
            [("historical", 5), ("live", 5)],
        )

    def test_H30_alert_event_contains_agreed_four_fields(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1500, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 2)
        for ev in alerts:
            self.assertEqual(set(ev["payloadKeys"]), {"rule", "state", "timestamp", "message"})
            self.assertEqual(ev["payload"]["rule"], "household")
            self.assertFalse(ev["hasReq"])
            self.assertFalse(ev["hasRes"])
            self.assertFalse(ev["hasHeaders"])
            self.assertFalse(ev["hasCookies"])
            msg_lower = ev["payload"]["message"].lower()
            self.assertNotIn("safety", msg_lower)
            self.assertNotIn("fault", msg_lower)
            self.assertNotIn("hazard", msg_lower)

    def test_H31_alert_message_reflects_actual_power_and_configured_threshold(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        msg_default = self._get_captured()["alerts"][0]["payload"]["message"]
        self.assertIn("2430 W", msg_default)
        self.assertIn("2000 W", msg_default)

        self.setUp()
        self._set_config({"powerThresholdW": 1500})
        self._post_live(1650, "2026-12-22T12:02:00Z")
        msg_custom = self._get_captured()["alerts"][0]["payload"]["message"]
        self.assertIn("1650 W", msg_custom)
        self.assertIn("1500 W", msg_custom)

    def test_H32_recovery_preserves_correct_simulated_timestamp(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(1500, "2026-12-22T12:04:00.500Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 2)
        self.assertEqual(alerts[1]["payload"]["state"], "recovered")
        self.assertEqual(alerts[1]["payload"]["timestamp"], "2026-12-22T12:04:00.500Z")
        self.assertIn("1500 W", alerts[1]["payload"]["message"])

    def test_H33_all_appliances_off_recovers_active_warning(self) -> None:
        self._post_live(2430, "2026-12-22T12:02:00Z")
        self._post_live(0, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual([a["payload"]["state"] for a in alerts], ["active", "recovered"])
        self.assertIn("0 W", alerts[1]["payload"]["message"])

    # ------------------------------------------------------------------
    # Configuration readiness tests (H34 - H37)
    # ------------------------------------------------------------------

    def test_H34_missing_configuration_uses_2000W(self) -> None:
        self._set_config(clear=True)
        self._post_live(2000, "2026-12-22T12:02:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])
        self._post_live(2000.01, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertIn("2000 W", alerts[0]["payload"]["message"])

    def test_H35_invalid_configured_threshold_falls_back_safely(self) -> None:
        for bad_cfg in (
            {"powerThresholdW": -500},
            {"powerThresholdW": 0},
            {"powerThresholdW": "1500"},
            {"powerThresholdW": None},
            {},
            "invalid",
        ):
            with self.subTest(bad_cfg=bad_cfg):
                self.setUp()
                self._set_config(bad_cfg)
                self._post_live(2000, "2026-12-22T12:02:00Z")
                self.assertEqual(self._get_captured()["alerts"], [])
                self._post_live(2001, "2026-12-22T12:04:00Z")
                alerts = self._get_captured()["alerts"]
                self.assertEqual(len(alerts), 1)
                self.assertIn("2000 W", alerts[0]["payload"]["message"])

    def test_H36_alternative_valid_threshold_is_respected(self) -> None:
        self._set_config({"powerThresholdW": 1500})
        self._post_live(1500, "2026-12-22T12:02:00Z")
        self.assertEqual(self._get_captured()["alerts"], [])
        self._post_live(1530, "2026-12-22T12:04:00Z")
        alerts = self._get_captured()["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertIn("1500 W", alerts[0]["payload"]["message"])

    def test_H37_recovery_threshold_recalculated_from_configured_threshold(self) -> None:
        # 1500 W * 0.90 = 1350 W recovery threshold
        self._set_config({"powerThresholdW": 1500})
        self._post_live(1600, "2026-12-22T12:02:00Z")
        self._post_live(1350.01, "2026-12-22T12:04:00Z")
        self.assertEqual([a["payload"]["state"] for a in self._get_captured()["alerts"]], ["active"])
        self._post_live(1350, "2026-12-22T12:06:00Z")
        self.assertEqual(
            [a["payload"]["state"] for a in self._get_captured()["alerts"]],
            ["active", "recovered"],
        )

    # ------------------------------------------------------------------
    # Complete demonstration sequence (H38)
    # ------------------------------------------------------------------

    def test_H38_complete_demonstration_sequence(self) -> None:
        sequence = [
            (1500, "2026-12-22T12:02:00Z"),
            (2000, "2026-12-22T12:04:00Z"),
            (2430, "2026-12-22T12:06:00Z"),
            (2350, "2026-12-22T12:08:00Z"),
            (1950, "2026-12-22T12:10:00Z"),
            (1800, "2026-12-22T12:12:00Z"),
            (1500, "2026-12-22T12:14:00Z"),
        ]
        for w, ts in sequence:
            self._post_live(w, ts)

        captured = self._get_captured()
        alerts = captured["alerts"]
        self.assertEqual(len(alerts), 2)
        self.assertEqual(alerts[0]["payload"]["rule"], "household")
        self.assertEqual(alerts[0]["payload"]["state"], "active")
        self.assertEqual(alerts[0]["payload"]["timestamp"], "2026-12-22T12:06:00Z")
        self.assertIn("2430 W", alerts[0]["payload"]["message"])

        self.assertEqual(alerts[1]["payload"]["rule"], "household")
        self.assertEqual(alerts[1]["payload"]["state"], "recovered")
        self.assertEqual(alerts[1]["payload"]["timestamp"], "2026-12-22T12:12:00Z")
        self.assertIn("1800 W", alerts[1]["payload"]["message"])

        # All 7 snapshots must still reach dashboard aggregation and storage
        self.assertEqual(
            [d["totalWatts"] for d in captured["dashboard"]],
            [1500, 2000, 2430, 2350, 1950, 1800, 1500],
        )
        self.assertEqual(len(captured["storage"]), 7)
        self.assertTrue(all(s["mode"] == "live" and s["readingCount"] == 5 for s in captured["storage"]))


if __name__ == "__main__":
    unittest.main()
