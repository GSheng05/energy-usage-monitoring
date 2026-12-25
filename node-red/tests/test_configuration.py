"""Automated integration tests for runtime alert threshold configuration management.

Runs all six real Node-RED staging flows (``ingestion.json``, ``routing.json``,
``aggregation.json``, ``household_alerts.json``, ``prolonged_usage.json``, and
``configuration.json``) together inside an isolated temporary Node-RED runtime
launched directly via ``node node_modules/node-red/red.js`` (no directory
junctions or symlinks).

Run from repository root:
    python -m unittest node-red/tests/test_configuration.py -v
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
CONFIGURATION_FLOW_PATH = NODE_RED_DIR / "flows" / "configuration.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"

DEFAULT_CONFIG: dict[str, Any] = {
    "powerThresholdW": 2000,
    "airconDurationMin": 240,
    "lightsDurationMin": 180,
}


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


def _build_configuration_test_harness(
    cfg_in_id: str,
    cfg_status_out_id: str,
    household_alerts_out_id: str,
    prolonged_alerts_out_id: str,
    live_readings_out_id: str,
    storage_out_id: str,
) -> list[dict[str, Any]]:
    """Build test-only receivers and config injectors in the temporary runtime."""
    tab_id = "config_test_harness_tab"

    status_capture_code = "\n".join([
        "const copyPayload = msg.payload === undefined ? undefined : JSON.parse(JSON.stringify(msg.payload));",
        "const record = {",
        "    keys: Object.keys(msg),",
        "    payloadKeys: msg.payload && typeof msg.payload === 'object' && !Array.isArray(msg.payload) ? Object.keys(msg.payload) : [],",
        "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
        "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
        "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
        "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
        "    payload: copyPayload",
        "};",
        "if (flow.get('mutateAck') === true && msg.payload && msg.payload.settings && typeof msg.payload.settings === 'object') {",
        "    msg.payload.settings.powerThresholdW = 99999;",
        "    msg.payload.settings.tampered = true;",
        "}",
        "if (flow.get('startupCaptured') !== true) {",
        "    const startupList = flow.get('startupStatusEvents') || [];",
        "    startupList.push(record);",
        "    flow.set('startupStatusEvents', startupList);",
        "    const g = global.get('alertConfig');",
        "    flow.set('startupGlobalConfig', g === undefined ? null : JSON.parse(JSON.stringify(g)));",
        "}",
        "const events = flow.get('statusEvents') || [];",
        "events.push(record);",
        "flow.set('statusEvents', events);",
        "return null;",
    ])

    def _alert_capture(bucket_key: str) -> str:
        return "\n".join([
            f"const events = flow.get('{bucket_key}') || [];",
            "events.push({",
            "    keys: Object.keys(msg),",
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

    inject_config_code = "\n".join([
        "function decodeSpecial(val) {",
        "    if (val === '__NaN__') return Number.NaN;",
        "    if (val === '__Infinity__') return Number.POSITIVE_INFINITY;",
        "    if (val === '__NegInfinity__') return Number.NEGATIVE_INFINITY;",
        "    if (val === '__undefined__') return undefined;",
        "    if (Array.isArray(val)) return val.map(decodeSpecial);",
        "    if (val !== null && typeof val === 'object') {",
        "        const out = {};",
        "        for (const k of Object.keys(val)) {",
        "            out[k] = decodeSpecial(val[k]);",
        "        }",
        "        return out;",
        "    }",
        "    return val;",
        "}",
        "const spec = msg.payload || {};",
        "const decoded = Object.prototype.hasOwnProperty.call(spec, 'payload') ? decodeSpecial(spec.payload) : undefined;",
        "const internalMsg = { payload: decoded };",
        "const httpReply = {",
        "    _msgid: msg._msgid,",
        "    req: msg.req,",
        "    res: msg.res,",
        "    statusCode: 202,",
        "    headers: { 'content-type': 'application/json; charset=utf-8' },",
        "    payload: { sent: true }",
        "};",
        "return [httpReply, internalMsg];",
    ])

    get_events_code = "\n".join([
        "const g = global.get('alertConfig');",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = {",
        "    startupStatus: flow.get('startupStatusEvents') || [],",
        "    startupGlobalConfig: flow.get('startupGlobalConfig') || null,",
        "    status: flow.get('statusEvents') || [],",
        "    household: flow.get('householdEvents') || [],",
        "    prolonged: flow.get('prolongedEvents') || [],",
        "    dashboard: flow.get('dashboardEvents') || [],",
        "    storage: flow.get('storageEvents') || [],",
        "    globalConfig: g === undefined ? null : JSON.parse(JSON.stringify(g))",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('startupCaptured', true);",
        "flow.set('statusEvents', []);",
        "flow.set('householdEvents', []);",
        "flow.set('prolongedEvents', []);",
        "flow.set('dashboardEvents', []);",
        "flow.set('storageEvents', []);",
        "flow.set('mutateAck', false);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    mutate_toggle_code = "\n".join([
        "const spec = msg.payload || {};",
        "flow.set('mutateAck', spec.enabled === true);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { mutateAck: flow.get('mutateAck') === true };",
        "return msg;",
    ])

    return [
        {
            "id": tab_id,
            "type": "tab",
            "label": "Configuration Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers and config injector for alert configuration tests.",
        },
        {
            "id": "config_test_status_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test config status in",
            "links": [cfg_status_out_id],
            "x": 150,
            "y": 80,
            "wires": [["config_test_status_capture"]],
        },
        {
            "id": "config_test_status_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture config acknowledgement",
            "func": status_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "config_test_household_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test household alerts in",
            "links": [household_alerts_out_id],
            "x": 150,
            "y": 140,
            "wires": [["config_test_household_capture"]],
        },
        {
            "id": "config_test_household_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture household alert",
            "func": _alert_capture("householdEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "config_test_prolonged_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test prolonged alerts in",
            "links": [prolonged_alerts_out_id],
            "x": 150,
            "y": 200,
            "wires": [["config_test_prolonged_capture"]],
        },
        {
            "id": "config_test_prolonged_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture prolonged alert",
            "func": _alert_capture("prolongedEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "config_test_dash_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test dashboard in",
            "links": [live_readings_out_id],
            "x": 150,
            "y": 260,
            "wires": [["config_test_dash_capture"]],
        },
        {
            "id": "config_test_dash_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture dashboard snapshot",
            "func": dash_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 260,
            "wires": [[]],
        },
        {
            "id": "config_test_storage_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test storage in",
            "links": [storage_out_id],
            "x": 150,
            "y": 320,
            "wires": [["config_test_storage_capture"]],
        },
        {
            "id": "config_test_storage_capture",
            "type": "function",
            "z": tab_id,
            "name": "Capture storage batch",
            "func": storage_capture_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 320,
            "wires": [[]],
        },
        {
            "id": "config_test_send_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/config",
            "url": "/__test/config",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 400,
            "wires": [["config_test_send_fn"]],
        },
        {
            "id": "config_test_send_fn",
            "type": "function",
            "z": tab_id,
            "name": "Inject config message",
            "func": inject_config_code,
            "outputs": 2,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 400,
            "wires": [["config_test_http_res"], ["config_test_send_out"]],
        },
        {
            "id": "config_test_send_out",
            "type": "link out",
            "z": tab_id,
            "name": "Test config out",
            "mode": "link",
            "links": [cfg_in_id],
            "x": 680,
            "y": 420,
            "wires": [],
        },
        {
            "id": "config_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 460,
            "wires": [["config_test_get_fn"]],
        },
        {
            "id": "config_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return test state",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 460,
            "wires": [["config_test_http_res"]],
        },
        {
            "id": "config_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 520,
            "wires": [["config_test_reset_fn"]],
        },
        {
            "id": "config_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset test buckets",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 520,
            "wires": [["config_test_http_res"]],
        },
        {
            "id": "config_test_mutate_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/mutate-ack",
            "url": "/__test/mutate-ack",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 160,
            "y": 580,
            "wires": [["config_test_mutate_fn"]],
        },
        {
            "id": "config_test_mutate_fn",
            "type": "function",
            "z": tab_id,
            "name": "Toggle ack mutation",
            "func": mutate_toggle_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 580,
            "wires": [["config_test_http_res"]],
        },
        {
            "id": "config_test_http_res",
            "type": "http response",
            "z": tab_id,
            "name": "Test HTTP response",
            "statusCode": "",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 690,
            "y": 500,
            "wires": [],
        },
    ]


class ConfigurationFlowTests(unittest.TestCase):
    """End-to-end tests running all six standalone Node-RED flows together."""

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
            CONFIGURATION_FLOW_PATH,
            NODE_RED_ENTRY,
        ):
            if not path.is_file():
                raise FileNotFoundError(f"Required file not found: {path}")

        cls.temp_dir = Path(tempfile.mkdtemp(prefix="configuration-test-"))
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))
        aggregation_nodes = json.loads(AGGREGATION_FLOW_PATH.read_text(encoding="utf-8"))
        household_nodes = json.loads(HOUSEHOLD_ALERTS_FLOW_PATH.read_text(encoding="utf-8"))
        prolonged_nodes = json.loads(PROLONGED_FLOW_PATH.read_text(encoding="utf-8"))
        config_nodes = json.loads(CONFIGURATION_FLOW_PATH.read_text(encoding="utf-8"))

        cfg_in = next(
            (n for n in config_nodes if n.get("type") == "link in" and n.get("name") == "Configuration in"),
            None,
        )
        cfg_status_out = next(
            (n for n in config_nodes if n.get("type") == "link out" and n.get("name") == "Configuration status out"),
            None,
        )
        household_out = next((n for n in household_nodes if n.get("id") == "household_alert_alerts_out"), None)
        prolonged_out = next((n for n in prolonged_nodes if n.get("id") == "duration_alerts_out"), None)
        live_readings_out = next((n for n in aggregation_nodes if n.get("id") == "aggregation_live_readings_out"), None)
        storage_out = next((n for n in routing_nodes if n.get("id") == "routing_storage_out"), None)

        if not (cfg_in and cfg_status_out and household_out and prolonged_out and live_readings_out and storage_out):
            raise AssertionError("Required Link nodes not found across standalone flow exports")

        cfg_in["links"] = list(cfg_in.get("links") or []) + ["config_test_send_out"]
        cfg_status_out["links"] = list(cfg_status_out.get("links") or []) + ["config_test_status_in"]
        household_out["links"] = list(household_out.get("links") or []) + ["config_test_household_in"]
        prolonged_out["links"] = list(prolonged_out.get("links") or []) + ["config_test_prolonged_in"]
        live_readings_out["links"] = list(live_readings_out.get("links") or []) + ["config_test_dash_in"]
        storage_out["links"] = list(storage_out.get("links") or []) + ["config_test_storage_in"]

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + aggregation_nodes
            + household_nodes
            + prolonged_nodes
            + config_nodes
            + _build_configuration_test_harness(
                cfg_in["id"],
                cfg_status_out["id"],
                household_out["id"],
                prolonged_out["id"],
                live_readings_out["id"],
                storage_out["id"],
            )
        )
        flows_file = cls.temp_dir / "flows.json"
        flows_file.write_text(json.dumps(combined_flows, indent=2), encoding="utf-8")

        settings_js = (
            "module.exports = {\n"
            f"    uiPort: {cls.port},\n"
            '    uiHost: "127.0.0.1",\n'
            '    flowFile: "flows.json",\n'
            '    credentialSecret: "configuration-test-secret",\n'
            "    editorTheme: { tours: false },\n"
            '    logging: { console: { level: "warn", metrics: false, audit: false } }\n'
            "};\n"
        )
        (cls.temp_dir / "settings.js").write_text(settings_js, encoding="utf-8")

        log_handle = cls.log_path.open("w", encoding="utf-8")
        cls._log_handle = log_handle
        env = os.environ.copy()
        env["NODE_RED_ENABLE_PROJECTS"] = "false"

        cls.process = subprocess.Popen(
            ["node", str(NODE_RED_ENTRY), "--userDir", str(cls.temp_dir), str(flows_file)],
            cwd=str(NODE_RED_DIR),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        cls._wait_until_ready(timeout_s=30.0)
        # Allow startup inject (onceDelay: 0.1s) to publish initial configuration status.
        cls._wait_for_startup_status(timeout_s=2.0)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "process", None) is not None and cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
        if getattr(cls, "_log_handle", None) is not None:
            cls._log_handle.close()
        if getattr(cls, "temp_dir", None) is not None and cls.temp_dir.exists():
            shutil.rmtree(cls.temp_dir, ignore_errors=True)

    @classmethod
    def _wait_until_ready(cls, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                log_text = cls.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(
                    f"Node-RED exited early (code {cls.process.returncode}). Logs:\n{log_text}"
                )
            try:
                status, _ = cls._http_request("GET", "/__test/events")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.15)
        log_text = cls.log_path.read_text(encoding="utf-8", errors="replace")
        raise TimeoutError(f"Node-RED did not become ready within {timeout_s}s. Logs:\n{log_text}")

    @classmethod
    def _wait_for_startup_status(cls, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            status, body = cls._http_request("GET", "/__test/events")
            if status == 200:
                data = json.loads(body)
                if len(data.get("startupStatus", [])) >= 1:
                    return
            time.sleep(0.05)

    @classmethod
    def _http_request(
        cls,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, raw
        finally:
            conn.close()

    def setUp(self) -> None:
        # Reset isolated alert engine node contexts via Node-RED Admin Context API.
        for ctx_path in (
            "/context/node/household_alert_evaluate/householdAlertState",
            "/context/node/duration_evaluate/prolongedUsageState",
        ):
            status, body = self._http_request("DELETE", ctx_path)
            self.assertIn(status, (200, 204, 404), f"Failed to clear {ctx_path}: {status} {body}")

        # Reset buckets and restore defaults through the real Configuration in Link node
        # for non-initialisation tests (startup snapshot is preserved in startupStatusEvents).
        status, _ = self._http_request("POST", "/__test/reset", body=b"{}", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)

        if not self._testMethodName.startswith(("test_c01_", "test_c02_", "test_c03_", "test_c04_", "test_c05_")):
            self._submit_config(DEFAULT_CONFIG, wait_for_ack=False)
            time.sleep(0.08)
            status, _ = self._http_request("POST", "/__test/reset", body=b"{}", headers={"Content-Type": "application/json"})
            self.assertEqual(status, 200)

    def _get_state(self) -> dict[str, Any]:
        status, body = self._http_request("GET", "/__test/events")
        self.assertEqual(status, 200, f"Unexpected /__test/events response: {status} {body}")
        return json.loads(body)

    def _set_mutate_ack(self, enabled: bool) -> None:
        raw = json.dumps({"enabled": enabled}).encode("utf-8")
        status, body = self._http_request(
            "POST",
            "/__test/mutate-ack",
            body=raw,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, body)

    def _submit_config(self, payload: Any, *, wait_for_ack: bool = True) -> dict[str, Any] | None:
        before_count = len(self._get_state()["status"]) if wait_for_ack else 0
        raw = json.dumps({"payload": payload}).encode("utf-8")
        status, body = self._http_request(
            "POST",
            "/__test/config",
            body=raw,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 202, f"Config inject failed: {status} {body}")
        if not wait_for_ack:
            return None

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            state = self._get_state()
            if len(state["status"]) > before_count:
                # Brief settle window to ensure no duplicate/loop acks arrive.
                time.sleep(0.05)
                state = self._get_state()
                self.assertEqual(
                    len(state["status"]),
                    before_count + 1,
                    f"Expected exactly 1 acknowledgement per update, got {len(state['status']) - before_count}",
                )
                return state["status"][-1]
            time.sleep(0.02)
        self.fail(f"No configuration acknowledgement received for payload {payload!r}")
        return None

    def _post_live(
        self,
        timestamp: str,
        *,
        fridge: float = 0,
        aircon: float = 0,
        lights: float = 0,
        washing_machine: float = 0,
        kettle: float = 0,
    ) -> dict[str, Any]:
        before_dash = len(self._get_state()["dashboard"])
        batch = _live_batch(
            timestamp,
            fridge=fridge,
            aircon=aircon,
            lights=lights,
            washing_machine=washing_machine,
            kettle=kettle,
        )
        raw = json.dumps(batch).encode("utf-8")
        status, body = self._http_request(
            "POST",
            "/readings?mode=live",
            body=raw,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, f"POST /readings?mode=live failed: {status} {body}")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            state = self._get_state()
            if len(state["dashboard"]) > before_dash:
                time.sleep(0.05)
                return self._get_state()
            time.sleep(0.02)
        self.fail(f"Dashboard snapshot did not arrive for timestamp {timestamp}")
        return {}

    # ------------------------------------------------------------------
    # Initialisation tests (C01 - C05)
    # ------------------------------------------------------------------

    def test_c01_initial_default_power_threshold_2000w(self) -> None:
        state = self._get_state()
        self.assertGreaterEqual(len(state["startupStatus"]), 1, "Missing startup acknowledgement")
        self.assertEqual(state["startupStatus"][0]["payload"]["settings"]["powerThresholdW"], 2000)
        self.assertEqual(state["startupGlobalConfig"]["powerThresholdW"], 2000)

    def test_c02_initial_default_aircon_duration_240min(self) -> None:
        state = self._get_state()
        self.assertGreaterEqual(len(state["startupStatus"]), 1, "Missing startup acknowledgement")
        self.assertEqual(state["startupStatus"][0]["payload"]["settings"]["airconDurationMin"], 240)
        self.assertEqual(state["startupGlobalConfig"]["airconDurationMin"], 240)

    def test_c03_initial_default_lights_duration_180min(self) -> None:
        state = self._get_state()
        self.assertGreaterEqual(len(state["startupStatus"]), 1, "Missing startup acknowledgement")
        self.assertEqual(state["startupStatus"][0]["payload"]["settings"]["lightsDurationMin"], 180)
        self.assertEqual(state["startupGlobalConfig"]["lightsDurationMin"], 180)

    def test_c04_startup_acknowledgement_contains_effective_settings(self) -> None:
        state = self._get_state()
        self.assertEqual(len(state["startupStatus"]), 1, "Expected exactly one startup acknowledgement")
        ack = state["startupStatus"][0]
        self.assertFalse(ack["hasReq"])
        self.assertFalse(ack["hasRes"])
        self.assertFalse(ack["hasHeaders"])
        self.assertFalse(ack["hasCookies"])
        self.assertEqual(
            ack["payload"],
            {
                "accepted": True,
                "settings": DEFAULT_CONFIG,
                "error": None,
            },
        )

    def test_c05_initial_settings_contain_only_three_approved_fields(self) -> None:
        state = self._get_state()
        self.assertGreaterEqual(len(state["startupStatus"]), 1)
        expected_keys = {"powerThresholdW", "airconDurationMin", "lightsDurationMin"}
        self.assertEqual(set(state["startupStatus"][0]["payload"]["settings"].keys()), expected_keys)
        self.assertEqual(set(state["startupGlobalConfig"].keys()), expected_keys)

    # ------------------------------------------------------------------
    # Valid update tests (C06 - C12)
    # ------------------------------------------------------------------

    def test_c06_valid_complete_configuration_accepted(self) -> None:
        target = {"powerThresholdW": 2500, "airconDurationMin": 180, "lightsDurationMin": 120}
        ack = self._submit_config(target)
        self.assertEqual(ack["payload"], {"accepted": True, "settings": target, "error": None})

    def test_c07_all_three_settings_update_atomically(self) -> None:
        target = {"powerThresholdW": 1750, "airconDurationMin": 90, "lightsDurationMin": 60}
        ack = self._submit_config(target)
        self.assertTrue(ack["payload"]["accepted"])
        self.assertEqual(ack["payload"]["settings"], target)
        state = self._get_state()
        self.assertEqual(state["globalConfig"], target)

    def test_c08_repeated_identical_configuration_remains_valid(self) -> None:
        target = {"powerThresholdW": 2200, "airconDurationMin": 200, "lightsDurationMin": 150}
        ack1 = self._submit_config(target)
        ack2 = self._submit_config(target)
        self.assertEqual(ack1["payload"], {"accepted": True, "settings": target, "error": None})
        self.assertEqual(ack2["payload"], {"accepted": True, "settings": target, "error": None})

    def test_c09_positive_fractional_values_supported(self) -> None:
        target = {"powerThresholdW": 1850.5, "airconDurationMin": 120.5, "lightsDurationMin": 45.25}
        ack = self._submit_config(target)
        self.assertEqual(ack["payload"], {"accepted": True, "settings": target, "error": None})
        self.assertEqual(self._get_state()["globalConfig"], target)

    def test_c10_successful_acknowledgement_contains_null_error(self) -> None:
        target = {"powerThresholdW": 2100, "airconDurationMin": 210, "lightsDurationMin": 160}
        ack = self._submit_config(target)
        self.assertEqual(set(ack["payload"].keys()), {"accepted", "settings", "error"})
        self.assertIsNone(ack["payload"]["error"])
        self.assertFalse(ack["hasReq"])
        self.assertFalse(ack["hasRes"])
        self.assertFalse(ack["hasHeaders"])
        self.assertFalse(ack["hasCookies"])

    def test_c11_every_update_emits_exactly_one_acknowledgement(self) -> None:
        self._submit_config({"powerThresholdW": 1900, "airconDurationMin": 200, "lightsDurationMin": 150})
        self._submit_config({"powerThresholdW": -100, "airconDurationMin": 200, "lightsDurationMin": 150})
        self._submit_config({"powerThresholdW": 2100, "airconDurationMin": 220, "lightsDurationMin": 170})
        state = self._get_state()
        self.assertEqual(len(state["status"]), 3)
        self.assertEqual([e["payload"]["accepted"] for e in state["status"]], [True, False, True])

    def test_c12_mutating_acknowledgement_cannot_modify_stored_settings(self) -> None:
        self._set_mutate_ack(True)
        target = {"powerThresholdW": 2500, "airconDurationMin": 180, "lightsDurationMin": 120}
        self._submit_config(target)
        state = self._get_state()
        self.assertEqual(state["globalConfig"], target)
        self.assertNotIn("tampered", state["globalConfig"])

        # Also verify invalid ack mutation cannot corrupt stored settings.
        self._submit_config({"powerThresholdW": -1, "airconDurationMin": 180, "lightsDurationMin": 120})
        state2 = self._get_state()
        self.assertEqual(state2["globalConfig"], target)
        self.assertNotIn("tampered", state2["globalConfig"])

    # ------------------------------------------------------------------
    # Invalid configuration tests (C13 - C27)
    # ------------------------------------------------------------------

    def test_c13_reject_null(self) -> None:
        ack = self._submit_config(None)
        self.assertFalse(ack["payload"]["accepted"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)
        self.assertIsInstance(ack["payload"]["error"], str)

    def test_c14_reject_array(self) -> None:
        ack = self._submit_config([2000, 240, 180])
        self.assertFalse(ack["payload"]["accepted"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)
        self.assertIsInstance(ack["payload"]["error"], str)

    def test_c15_reject_empty_object(self) -> None:
        ack = self._submit_config({})
        self.assertFalse(ack["payload"]["accepted"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)
        self.assertIsInstance(ack["payload"]["error"], str)

    def test_c16_reject_missing_power_threshold(self) -> None:
        ack = self._submit_config({"airconDurationMin": 240, "lightsDurationMin": 180})
        self.assertFalse(ack["payload"]["accepted"])
        self.assertIn("powerThresholdW", ack["payload"]["error"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c17_reject_missing_aircon_duration(self) -> None:
        ack = self._submit_config({"powerThresholdW": 2000, "lightsDurationMin": 180})
        self.assertFalse(ack["payload"]["accepted"])
        self.assertIn("airconDurationMin", ack["payload"]["error"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c18_reject_missing_lights_duration(self) -> None:
        ack = self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 240})
        self.assertFalse(ack["payload"]["accepted"])
        self.assertIn("lightsDurationMin", ack["payload"]["error"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c19_reject_zero(self) -> None:
        for field in ("powerThresholdW", "airconDurationMin", "lightsDurationMin"):
            candidate = dict(DEFAULT_CONFIG)
            candidate[field] = 0
            ack = self._submit_config(candidate)
            self.assertFalse(ack["payload"]["accepted"], f"Expected rejection for {field}=0")
            self.assertIn(field, ack["payload"]["error"])
            self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c20_reject_negative_values(self) -> None:
        for field, bad_val in (("powerThresholdW", -500), ("airconDurationMin", -10), ("lightsDurationMin", -0.5)):
            candidate = dict(DEFAULT_CONFIG)
            candidate[field] = bad_val
            ack = self._submit_config(candidate)
            self.assertFalse(ack["payload"]["accepted"], f"Expected rejection for {field}={bad_val}")
            self.assertIn(field, ack["payload"]["error"])
            self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c21_reject_numeric_strings(self) -> None:
        for field, bad_val in (("powerThresholdW", "2000"), ("airconDurationMin", "240"), ("lightsDurationMin", "180")):
            candidate = dict(DEFAULT_CONFIG)
            candidate[field] = bad_val
            ack = self._submit_config(candidate)
            self.assertFalse(ack["payload"]["accepted"], f"Expected rejection for string {field}")
            self.assertIn(field, ack["payload"]["error"])
            self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c22_reject_booleans(self) -> None:
        for field, bad_val in (("powerThresholdW", True), ("airconDurationMin", False), ("lightsDurationMin", True)):
            candidate = dict(DEFAULT_CONFIG)
            candidate[field] = bad_val
            ack = self._submit_config(candidate)
            self.assertFalse(ack["payload"]["accepted"], f"Expected rejection for bool {field}")
            self.assertIn(field, ack["payload"]["error"])
            self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c23_reject_non_finite_values(self) -> None:
        # Uses test-only descriptor tokens decoded to real JS NaN / Infinity / -Infinity / undefined.
        cases = [
            ("powerThresholdW", "__NaN__"),
            ("airconDurationMin", "__Infinity__"),
            ("lightsDurationMin", "__NegInfinity__"),
            ("powerThresholdW", "__undefined__"),
        ]
        for field, token in cases:
            candidate = dict(DEFAULT_CONFIG)
            candidate[field] = token
            ack = self._submit_config(candidate)
            self.assertFalse(ack["payload"]["accepted"], f"Expected rejection for {field}={token}")
            self.assertIn(field, ack["payload"]["error"])
            self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c24_reject_unsupported_settings(self) -> None:
        candidate = dict(DEFAULT_CONFIG)
        candidate["dailyBudgetKwh"] = 15
        ack = self._submit_config(candidate)
        self.assertFalse(ack["payload"]["accepted"])
        self.assertIn("dailyBudgetKwh", ack["payload"]["error"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c25_reject_attempts_to_change_recovery_ratio(self) -> None:
        candidate = dict(DEFAULT_CONFIG)
        candidate["recoveryRatio"] = 0.85
        ack = self._submit_config(candidate)
        self.assertFalse(ack["payload"]["accepted"])
        self.assertIn("recoveryRatio", ack["payload"]["error"])
        self.assertEqual(ack["payload"]["settings"], DEFAULT_CONFIG)

    def test_c26_invalid_updates_preserve_all_previous_effective_settings(self) -> None:
        custom = {"powerThresholdW": 2600, "airconDurationMin": 150, "lightsDurationMin": 90}
        self.assertTrue(self._submit_config(custom)["payload"]["accepted"])

        for bad in (
            None,
            {"powerThresholdW": 1800, "airconDurationMin": -1, "lightsDurationMin": 90},
            {"powerThresholdW": 1800, "airconDurationMin": 150, "lightsDurationMin": 90, "extra": 1},
            {"powerThresholdW": 1800},
        ):
            ack = self._submit_config(bad)
            self.assertFalse(ack["payload"]["accepted"])
            self.assertEqual(ack["payload"]["settings"], custom)
            self.assertEqual(self._get_state()["globalConfig"], custom)

    def test_c27_invalid_updates_produce_meaningful_error_messages(self) -> None:
        ack1 = self._submit_config({"powerThresholdW": -200, "airconDurationMin": 240, "lightsDurationMin": 180})
        self.assertFalse(ack1["payload"]["accepted"])
        self.assertEqual(ack1["payload"]["error"], "powerThresholdW must be a finite positive number.")

        ack2 = self._submit_config({"powerThresholdW": 2000, "airconDurationMin": "240", "lightsDurationMin": 180})
        self.assertFalse(ack2["payload"]["accepted"])
        self.assertEqual(ack2["payload"]["error"], "airconDurationMin must be a finite positive number.")

        ack3 = self._submit_config(None)
        self.assertFalse(ack3["payload"]["accepted"])
        self.assertIsInstance(ack3["payload"]["error"], str)
        self.assertGreater(len(ack3["payload"]["error"].strip()), 10)

    # ------------------------------------------------------------------
    # Household integration tests (C28 - C34)
    # ------------------------------------------------------------------

    def test_c28_updated_power_threshold_affects_next_live_snapshot(self) -> None:
        self.assertTrue(
            self._submit_config({"powerThresholdW": 1500, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        state = self._post_live("2026-12-22T10:00:00Z", aircon=1300, fridge=150, lights=150)
        self.assertEqual(len(state["household"]), 1)
        alert = state["household"][0]["payload"]
        self.assertEqual(alert["rule"], "household")
        self.assertEqual(alert["state"], "active")
        self.assertIn("1600 W", alert["message"])
        self.assertIn("1500 W", alert["message"])

    def test_c29_existing_hysteresis_ratio_remains_90_percent(self) -> None:
        # 1500 W threshold -> 90% recovery boundary is 1350 W.
        self.assertTrue(
            self._submit_config({"powerThresholdW": 1500, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        self._post_live("2026-12-22T10:00:00Z", aircon=1300, fridge=300)  # 1600 W -> ACTIVE
        state_mid = self._post_live("2026-12-22T10:02:00Z", aircon=1201, fridge=150)  # 1351 W -> stays ACTIVE
        self.assertEqual(len(state_mid["household"]), 1)

        state_rec = self._post_live("2026-12-22T10:04:00Z", aircon=1200, fridge=150)  # 1350 W -> RECOVERED
        self.assertEqual(len(state_rec["household"]), 2)
        self.assertEqual(state_rec["household"][1]["payload"]["state"], "recovered")

    def test_c30_lowering_threshold_preserves_state_until_next_live_snapshot(self) -> None:
        state1 = self._post_live("2026-12-22T10:00:00Z", aircon=1750, fridge=150)  # 1900 W < 2000 W -> NORMAL
        self.assertEqual(len(state1["household"]), 0)

        self.assertTrue(
            self._submit_config({"powerThresholdW": 1800, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        time.sleep(0.08)
        self.assertEqual(len(self._get_state()["household"]), 0, "Config edit must not trigger immediate alert")

        state2 = self._post_live("2026-12-22T10:02:00Z", aircon=1750, fridge=150)  # 1900 W > 1800 W -> ACTIVE
        self.assertEqual(len(state2["household"]), 1)
        self.assertEqual(state2["household"][0]["payload"]["state"], "active")

    def test_c31_raising_threshold_allows_recovery_on_next_snapshot_when_satisfied(self) -> None:
        # Trigger active at 2200 W under default 2000 W threshold.
        state1 = self._post_live("2026-12-22T10:00:00Z", kettle=2200)
        self.assertEqual(len(state1["household"]), 1)
        self.assertEqual(state1["household"][0]["payload"]["state"], "active")

        # Raise threshold to 3000 W (90% = 2700 W). No immediate recovery.
        self.assertTrue(
            self._submit_config({"powerThresholdW": 3000, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        time.sleep(0.08)
        self.assertEqual(len(self._get_state()["household"]), 1)

        # Next snapshot at 2500 W <= 2700 W recovers cleanly.
        state2 = self._post_live("2026-12-22T10:02:00Z", kettle=2200, fridge=300)
        self.assertEqual(len(state2["household"]), 2)
        self.assertEqual(state2["household"][1]["payload"]["state"], "recovered")

    def test_c32_configuration_changes_alone_emit_no_consumption_alerts(self) -> None:
        self._submit_config({"powerThresholdW": 100, "airconDurationMin": 1, "lightsDurationMin": 1})
        self._submit_config({"powerThresholdW": 5000, "airconDurationMin": 500, "lightsDurationMin": 500})
        self._submit_config({"powerThresholdW": -10, "airconDurationMin": 10, "lightsDurationMin": 10})
        time.sleep(0.08)
        state = self._get_state()
        self.assertEqual(len(state["household"]), 0)
        self.assertEqual(len(state["prolonged"]), 0)

    def test_c33_invalid_edits_cannot_change_household_alert_behaviour(self) -> None:
        self.assertTrue(
            self._submit_config({"powerThresholdW": 1800, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        self.assertFalse(
            self._submit_config({"powerThresholdW": 500, "airconDurationMin": -1, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        # 1750 W must NOT trigger because 1800 W was preserved.
        state1 = self._post_live("2026-12-22T10:00:00Z", aircon=1600, fridge=150)
        self.assertEqual(len(state1["household"]), 0)

        # 1850 W MUST trigger against preserved 1800 W.
        state2 = self._post_live("2026-12-22T10:02:00Z", aircon=1700, fridge=150)
        self.assertEqual(len(state2["household"]), 1)
        self.assertIn("1800 W", state2["household"][0]["payload"]["message"])

    def test_c34_configuration_edits_cannot_bypass_replay_protection(self) -> None:
        # Evaluate T=12:00:00Z at 1900 W (normal under 2000 W).
        state1 = self._post_live("2026-12-22T12:00:00Z", aircon=1750, fridge=150)
        self.assertEqual(len(state1["household"]), 0)

        # Lower threshold to 1500 W.
        self.assertTrue(
            self._submit_config({"powerThresholdW": 1500, "airconDurationMin": 240, "lightsDurationMin": 180})["payload"]["accepted"]
        )

        # Replay duplicate and older timestamps -> must still be ignored!
        self._post_live("2026-12-22T12:00:00Z", aircon=1750, fridge=150)
        state_old = self._post_live("2026-12-22T11:58:00Z", aircon=1750, fridge=150)
        self.assertEqual(len(state_old["household"]), 0)

        # Newer timestamp triggers with updated 1500 W threshold.
        state_new = self._post_live("2026-12-22T12:02:00Z", aircon=1750, fridge=150)
        self.assertEqual(len(state_new["household"]), 1)
        self.assertEqual(state_new["household"][0]["payload"]["timestamp"], "2026-12-22T12:02:00Z")

    # ------------------------------------------------------------------
    # Prolonged usage integration tests (C35 - C41)
    # ------------------------------------------------------------------

    def test_c35_updated_aircon_duration_respected(self) -> None:
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 60, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        state_before = self._post_live("2026-12-22T10:59:00Z", aircon=700)
        self.assertEqual(len(state_before["prolonged"]), 0)

        state_at = self._post_live("2026-12-22T11:00:00Z", aircon=700)
        self.assertEqual(len(state_at["prolonged"]), 1)
        self.assertEqual(state_at["prolonged"][0]["payload"]["rule"], "aircon")
        self.assertEqual(state_at["prolonged"][0]["payload"]["state"], "active")

    def test_c36_updated_lights_duration_respected(self) -> None:
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 240, "lightsDurationMin": 45})["payload"]["accepted"]
        )
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        state_before = self._post_live("2026-12-22T10:44:00Z", lights=80)
        self.assertEqual(len(state_before["prolonged"]), 0)

        state_at = self._post_live("2026-12-22T10:45:00Z", lights=80)
        self.assertEqual(len(state_at["prolonged"]), 1)
        self.assertEqual(state_at["prolonged"][0]["payload"]["rule"], "lights")
        self.assertEqual(state_at["prolonged"][0]["payload"]["state"], "active")

    def test_c37_lowering_duration_preserves_original_start_time(self) -> None:
        # Aircon runs continuously for 180 min under default 240 min limit.
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        state_180 = self._post_live("2026-12-22T13:00:00Z", aircon=700)
        self.assertEqual(len(state_180["prolonged"]), 0)

        # Lower duration to 120 min: no immediate warning, start time stays 10:00Z.
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 120, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        time.sleep(0.08)
        self.assertEqual(len(self._get_state()["prolonged"]), 0)

        # Next newer ON snapshot at 13:02Z (182 min elapsed >= 120 min) triggers immediately.
        state_next = self._post_live("2026-12-22T13:02:00Z", aircon=700)
        self.assertEqual(len(state_next["prolonged"]), 1)
        alert = state_next["prolonged"][0]["payload"]
        self.assertEqual(alert["rule"], "aircon")
        self.assertEqual(alert["state"], "active")
        self.assertIn("3 hours 2 minutes", alert["message"])

    def test_c38_increasing_duration_preserves_original_start_time(self) -> None:
        # Start aircon at 10:00Z; at 13:00Z (180 min) raise limit to 300 min.
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        self._post_live("2026-12-22T13:00:00Z", aircon=700)
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 300, "lightsDurationMin": 180})["payload"]["accepted"]
        )

        # At 14:00Z (240 min < 300 min) still no warning.
        state_240 = self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self.assertEqual(len(state_240["prolonged"]), 0)

        # At 15:00Z (300 min from original 10:00Z) triggers warning.
        state_300 = self._post_live("2026-12-22T15:00:00Z", aircon=700)
        self.assertEqual(len(state_300["prolonged"]), 1)
        self.assertEqual(state_300["prolonged"][0]["payload"]["rule"], "aircon")
        self.assertEqual(state_300["prolonged"][0]["payload"]["state"], "active")
        self.assertIn("5 hours", state_300["prolonged"][0]["payload"]["message"])

    def test_c39_existing_active_duration_warnings_remain_active_until_off(self) -> None:
        # Trigger active aircon alert at 14:00Z (240 min).
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        state_active = self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self.assertEqual(len(state_active["prolonged"]), 1)
        self.assertEqual(state_active["prolonged"][0]["payload"]["state"], "active")

        # Raise aircon limit to 600 min while alert is active.
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 600, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        # Continued ON does NOT recover or re-alert.
        state_on = self._post_live("2026-12-22T14:02:00Z", aircon=700)
        self.assertEqual(len(state_on["prolonged"]), 1)

        # Switching OFF emits recovery.
        state_off = self._post_live("2026-12-22T14:04:00Z", aircon=0)
        self.assertEqual(len(state_off["prolonged"]), 2)
        self.assertEqual(state_off["prolonged"][1]["payload"]["rule"], "aircon")
        self.assertEqual(state_off["prolonged"][1]["payload"]["state"], "recovered")

    def test_c40_invalid_edits_cannot_reset_active_sessions(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        self._post_live("2026-12-22T13:00:00Z", aircon=700)
        self.assertFalse(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": -60, "lightsDurationMin": 180})["payload"]["accepted"]
        )
        state_240 = self._post_live("2026-12-22T14:00:00Z", aircon=700)
        self.assertEqual(len(state_240["prolonged"]), 1)
        self.assertEqual(state_240["prolonged"][0]["payload"]["rule"], "aircon")
        self.assertEqual(state_240["prolonged"][0]["payload"]["state"], "active")

    def test_c41_changing_one_limit_does_not_reset_other_sessions(self) -> None:
        # Both aircon and lights start at 10:00Z.
        self._post_live("2026-12-22T10:00:00Z", aircon=700, lights=80)
        self._post_live("2026-12-22T11:00:00Z", aircon=700, lights=80)

        # Change only lightsDurationMin to 90 min (keep powerThresholdW=2000, airconDurationMin=240).
        self.assertTrue(
            self._submit_config({"powerThresholdW": 2000, "airconDurationMin": 240, "lightsDurationMin": 90})["payload"]["accepted"]
        )

        # At 11:30Z (90 min): lights triggers; aircon continues tracking from 10:00Z.
        state_90 = self._post_live("2026-12-22T11:30:00Z", aircon=700, lights=80)
        self.assertEqual(len(state_90["prolonged"]), 1)
        self.assertEqual(state_90["prolonged"][0]["payload"]["rule"], "lights")

        # At 14:00Z (240 min from original 10:00Z): aircon triggers cleanly.
        state_240 = self._post_live("2026-12-22T14:00:00Z", aircon=700, lights=80)
        self.assertEqual(len(state_240["prolonged"]), 2)
        self.assertEqual(state_240["prolonged"][1]["payload"]["rule"], "aircon")

    # ------------------------------------------------------------------
    # Complete demonstration sequence (C42)
    # ------------------------------------------------------------------

    def test_c42_complete_demonstration_sequence(self) -> None:
        # 1. Start with default settings.
        self.assertEqual(self._get_state()["globalConfig"], DEFAULT_CONFIG)

        # 2-3. Submit 1900 W snapshot -> confirm no household warning.
        state1 = self._post_live("2026-12-22T12:00:00Z", fridge=150, aircon=1300, lights=80, washing_machine=370)
        self.assertEqual(len(state1["household"]), 0)
        self.assertEqual(state1["dashboard"][-1]["totalWatts"], 1900)

        # 4-5. Update powerThresholdW to 1800 W while retaining default durations.
        updated = {"powerThresholdW": 1800, "airconDurationMin": 240, "lightsDurationMin": 180}
        ack_ok = self._submit_config(updated)
        self.assertEqual(ack_ok["payload"], {"accepted": True, "settings": updated, "error": None})

        # 6. Confirm no immediate consumption notification.
        time.sleep(0.08)
        state_after_cfg = self._get_state()
        self.assertEqual(len(state_after_cfg["household"]), 0)
        self.assertEqual(len(state_after_cfg["prolonged"]), 0)

        # 7-8. Submit newer 1900 W snapshot -> confirm one active warning.
        state2 = self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300, lights=80, washing_machine=370)
        self.assertEqual(len(state2["household"]), 1)
        active_alert = state2["household"][0]["payload"]
        self.assertEqual(active_alert["rule"], "household")
        self.assertEqual(active_alert["state"], "active")
        self.assertEqual(active_alert["timestamp"], "2026-12-22T12:02:00Z")
        self.assertIn("1900 W", active_alert["message"])
        self.assertIn("1800 W", active_alert["message"])

        # 9-10. Submit invalid threshold -500 W -> confirm rejection and preserved 1800 W.
        ack_bad = self._submit_config({"powerThresholdW": -500, "airconDurationMin": 240, "lightsDurationMin": 180})
        self.assertFalse(ack_bad["payload"]["accepted"])
        self.assertEqual(ack_bad["payload"]["settings"], updated)
        self.assertIsInstance(ack_bad["payload"]["error"], str)
        self.assertIn("powerThresholdW", ack_bad["payload"]["error"])
        self.assertEqual(self._get_state()["globalConfig"], updated)

        # 11-12. Submit newer 1620 W snapshot -> confirm recovery at 90% of 1800 W.
        state3 = self._post_live("2026-12-22T12:04:00Z", fridge=150, aircon=1300, lights=80, washing_machine=90)
        self.assertEqual(len(state3["household"]), 2)
        rec_alert = state3["household"][1]["payload"]
        self.assertEqual(rec_alert["rule"], "household")
        self.assertEqual(rec_alert["state"], "recovered")
        self.assertEqual(rec_alert["timestamp"], "2026-12-22T12:04:00Z")
        self.assertIn("1620 W", rec_alert["message"])

        # Verify storage and dashboard aggregation remained completely unaffected.
        self.assertEqual(len(state3["storage"]), 3)
        self.assertTrue(all(s["mode"] == "live" and s["readingCount"] == 5 for s in state3["storage"]))
        self.assertEqual([d["totalWatts"] for d in state3["dashboard"]], [1900, 1900, 1620])
        self.assertEqual(len(state3["prolonged"]), 0)


if __name__ == "__main__":
    unittest.main()
