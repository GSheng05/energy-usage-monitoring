"""Automated integration tests for analysis API polling and availability status.

Runs all seven real Node-RED staging flows (``ingestion.json``, ``routing.json``,
``aggregation.json``, ``household_alerts.json``, ``prolonged_usage.json``,
``configuration.json``, and ``analysis_polling.json``) together inside isolated
temporary Node-RED runtimes launched directly via ``node node_modules/node-red/red.js``
(no directory junctions or symlinks).

Includes:
- ``AnalysisPollingFlowTests`` (46 deterministic tests: P01-P32, P37-P50) against a
  configurable local ``ThreadingHTTPServer`` mock on ``127.0.0.1``.
- ``AnalysisPollingProductionTimingTests`` (4 real-timing tests: P33-P36) verifying
  unmodified startup trigger, 10-second polling interval, and 5-second request timeout.

Run from repository root:
    python -m unittest node-red/tests/test_analysis_polling.py -v
    python -m unittest discover -s node-red/tests -v
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


NODE_RED_DIR = Path(__file__).resolve().parents[1]
INGESTION_FLOW_PATH = NODE_RED_DIR / "flows" / "ingestion.json"
ROUTING_FLOW_PATH = NODE_RED_DIR / "flows" / "routing.json"
AGGREGATION_FLOW_PATH = NODE_RED_DIR / "flows" / "aggregation.json"
HOUSEHOLD_ALERTS_FLOW_PATH = NODE_RED_DIR / "flows" / "household_alerts.json"
PROLONGED_FLOW_PATH = NODE_RED_DIR / "flows" / "prolonged_usage.json"
CONFIGURATION_FLOW_PATH = NODE_RED_DIR / "flows" / "configuration.json"
ANALYSIS_POLLING_FLOW_PATH = NODE_RED_DIR / "flows" / "analysis_polling.json"
NODE_RED_ENTRY = NODE_RED_DIR / "node_modules" / "node-red" / "red.js"

VALID_ANALYSIS: dict[str, Any] = {
    "cost": 8.75,
    "peakHour": "22:00",
    "tip": "Reduce air conditioner usage during peak consumption periods.",
    "forecast": 120.0,
}

EMPTY_DATASET_ANALYSIS: dict[str, Any] = {
    "cost": 0,
    "peakHour": "N/A",
    "tip": "No readings available",
    "forecast": None,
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


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class MockAnalysisServer:
    """Configurable 127.0.0.1 mock server for the analysis service GET /analysis endpoint."""

    def __init__(self, port: int | None = None) -> None:
        self.port = port or _find_free_port()
        self._lock = threading.Lock()
        self._server: _ReusableThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.status_code: int = 200
            self.raw_body: bytes = json.dumps(VALID_ANALYSIS).encode("utf-8")
            self.content_type: str = "application/json; charset=utf-8"
            self.delay_s: float = 0.0
            self.request_count: int = 0
            self.request_times: list[float] = []
            self.active_requests: int = 0
            self.max_concurrent: int = 0
            self.methods_seen: list[str] = []
            self.paths_seen: list[str] = []
            self.bodies_seen: list[bytes] = []

    def configure(
        self,
        *,
        status: int = 200,
        json_body: Any = None,
        raw_body: bytes | str | None = None,
        delay_s: float = 0.0,
        content_type: str = "application/json; charset=utf-8",
    ) -> None:
        if raw_body is not None:
            encoded = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
        elif json_body is not None:
            encoded = json.dumps(json_body).encode("utf-8")
        else:
            encoded = json.dumps(VALID_ANALYSIS).encode("utf-8")
        with self._lock:
            self.status_code = status
            self.raw_body = encoded
            self.delay_s = delay_s
            self.content_type = content_type

    def start(self) -> None:
        if self._server is not None:
            return
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                with parent._lock:
                    parent.request_count += 1
                    parent.request_times.append(time.monotonic())
                    parent.active_requests += 1
                    if parent.active_requests > parent.max_concurrent:
                        parent.max_concurrent = parent.active_requests
                    parent.methods_seen.append("GET")
                    parent.paths_seen.append(self.path)
                    parent.bodies_seen.append(body)
                    status = parent.status_code
                    resp_body = parent.raw_body
                    delay = parent.delay_s
                    ctype = parent.content_type

                try:
                    if delay > 0:
                        # Sleep in short increments so server shutdown never hangs.
                        end_t = time.monotonic() + delay
                        while time.monotonic() < end_t:
                            time.sleep(min(0.05, max(0.0, end_t - time.monotonic())))
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(resp_body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if resp_body:
                        self.wfile.write(resp_body)
                except OSError:
                    # Expected when Node-RED aborts the socket on request timeout.
                    pass
                finally:
                    with parent._lock:
                        parent.active_requests = max(0, parent.active_requests - 1)

        self._server = _ReusableThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self._server = None
        self._thread = None

    def snapshot_stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "request_count": self.request_count,
                "request_times": list(self.request_times),
                "active_requests": self.active_requests,
                "max_concurrent": self.max_concurrent,
                "methods_seen": list(self.methods_seen),
                "paths_seen": list(self.paths_seen),
                "bodies_seen": list(self.bodies_seen),
            }


def _patch_analysis_flow_for_test(
    analysis_nodes: list[dict[str, Any]],
    *,
    mock_url: str,
    timeout_ms: int | None = None,
    disable_auto_poll: bool = False,
) -> list[dict[str, Any]]:
    """Patch only endpoint URL (and optional timeout/repeat) in isolated temp flow copy."""
    patched = json.loads(json.dumps(analysis_nodes))
    for node in patched:
        if node.get("id") == "analysis_prepare" and isinstance(node.get("func"), str):
            func = node["func"]
            func = func.replace("http://127.0.0.1:5000/analysis", mock_url)
            if timeout_ms is not None:
                func = re.sub(
                    r"const\s+REQUEST_TIMEOUT_MS\s*=\s*\d+\s*;",
                    f"const REQUEST_TIMEOUT_MS = {timeout_ms};",
                    func,
                )
            node["func"] = func
        if disable_auto_poll and node.get("id") == "analysis_poll_inject":
            node["once"] = False
            node["repeat"] = ""
    return patched


def _build_polling_test_harness(
    *,
    analysis_out_id: str,
    status_out_id: str,
    household_alerts_out_id: str | None = None,
    prolonged_alerts_out_id: str | None = None,
    live_readings_out_id: str | None = None,
    storage_out_id: str | None = None,
    cfg_in_id: str | None = None,
    cfg_status_out_id: str | None = None,
    prepare_node_id: str | None = None,
    response_node_id: str | None = None,
) -> list[dict[str, Any]]:
    """Build test-only receivers and triggers inside the isolated temporary runtime."""
    tab_id = "analysis_test_harness_tab"

    def _capture_code(bucket_key: str) -> str:
        return "\n".join([
            f"const events = flow.get('{bucket_key}') || [];",
            "events.push({",
            "    ts: Date.now(),",
            "    keys: Object.keys(msg),",
            "    hasReq: Object.prototype.hasOwnProperty.call(msg, 'req') || msg.req !== undefined,",
            "    hasRes: Object.prototype.hasOwnProperty.call(msg, 'res') || msg.res !== undefined,",
            "    hasHeaders: Object.prototype.hasOwnProperty.call(msg, 'headers') || msg.headers !== undefined,",
            "    hasCookies: Object.prototype.hasOwnProperty.call(msg, 'cookies') || msg.cookies !== undefined,",
            "    payload: msg.payload === undefined ? undefined : JSON.parse(JSON.stringify(msg.payload))",
            "});",
            f"flow.set('{bucket_key}', events);",
            "return null;",
        ])

    dash_capture_code = "\n".join([
        "const events = flow.get('dashboardEvents') || [];",
        "events.push({ timestamp: msg.payload && msg.payload.timestamp, totalWatts: msg.payload && msg.payload.totalWatts });",
        "flow.set('dashboardEvents', events);",
        "return null;",
    ])

    storage_capture_code = "\n".join([
        "const events = flow.get('storageEvents') || [];",
        "events.push({ mode: msg.mode, readingCount: msg.readingCount });",
        "flow.set('storageEvents', events);",
        "return null;",
    ])

    get_events_code = "\n".join([
        "const g = global.get('alertConfig');",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = {",
        "    analysis: flow.get('analysisEvents') || [],",
        "    status: flow.get('statusEvents') || [],",
        "    household: flow.get('householdEvents') || [],",
        "    prolonged: flow.get('prolongedEvents') || [],",
        "    dashboard: flow.get('dashboardEvents') || [],",
        "    storage: flow.get('storageEvents') || [],",
        "    configStatus: flow.get('configStatusEvents') || [],",
        "    diagnostics: flow.get('diagEvents') || [],",
        "    globalConfig: g === undefined ? null : JSON.parse(JSON.stringify(g))",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('analysisEvents', []);",
        "flow.set('statusEvents', []);",
        "flow.set('householdEvents', []);",
        "flow.set('prolongedEvents', []);",
        "flow.set('dashboardEvents', []);",
        "flow.set('storageEvents', []);",
        "flow.set('configStatusEvents', []);",
        "flow.set('diagEvents', []);",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    trigger_poll_code = "\n".join([
        "const httpReply = {",
        "    _msgid: msg._msgid,",
        "    req: msg.req,",
        "    res: msg.res,",
        "    statusCode: 202,",
        "    headers: { 'content-type': 'application/json; charset=utf-8' },",
        "    payload: { triggered: true }",
        "};",
        "return [httpReply, { payload: '' }];",
    ])

    inject_late_code = "\n".join([
        "const spec = msg.payload || {};",
        "const httpReply = {",
        "    _msgid: msg._msgid,",
        "    req: msg.req,",
        "    res: msg.res,",
        "    statusCode: 202,",
        "    headers: { 'content-type': 'application/json; charset=utf-8' },",
        "    payload: { injected: true }",
        "};",
        "const lateMsg = {",
        "    statusCode: spec.statusCode,",
        "    payload: spec.body,",
        "    analysisRequestId: spec.requestId",
        "};",
        "return [httpReply, lateMsg];",
    ])

    inject_cfg_code = "\n".join([
        "const spec = msg.payload || {};",
        "const httpReply = {",
        "    _msgid: msg._msgid,",
        "    req: msg.req,",
        "    res: msg.res,",
        "    statusCode: 202,",
        "    headers: { 'content-type': 'application/json; charset=utf-8' },",
        "    payload: { sent: true }",
        "};",
        "return [httpReply, { payload: spec.payload }];",
    ])

    nodes: list[dict[str, Any]] = [
        {
            "id": tab_id,
            "type": "tab",
            "label": "Analysis Polling Test Harness",
            "disabled": False,
            "info": "Temporary test-only receivers and triggers for analysis polling tests.",
        },
        {
            "id": "analysis_test_analysis_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test analysis in",
            "links": [analysis_out_id],
            "x": 150,
            "y": 80,
            "wires": [["analysis_test_analysis_cap"]],
        },
        {
            "id": "analysis_test_analysis_cap",
            "type": "function",
            "z": tab_id,
            "name": "Capture analysis out",
            "func": _capture_code("analysisEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 80,
            "wires": [[]],
        },
        {
            "id": "analysis_test_status_in",
            "type": "link in",
            "z": tab_id,
            "name": "Test status in",
            "links": [status_out_id],
            "x": 150,
            "y": 140,
            "wires": [["analysis_test_status_cap"]],
        },
        {
            "id": "analysis_test_status_cap",
            "type": "function",
            "z": tab_id,
            "name": "Capture status out",
            "func": _capture_code("statusEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 140,
            "wires": [[]],
        },
        {
            "id": "analysis_test_diag_cap",
            "type": "function",
            "z": tab_id,
            "name": "Capture diagnostics",
            "func": _capture_code("diagEvents"),
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 200,
            "wires": [[]],
        },
        {
            "id": "analysis_test_get_in",
            "type": "http in",
            "z": tab_id,
            "name": "GET /__test/events",
            "url": "/__test/events",
            "method": "get",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 520,
            "wires": [["analysis_test_get_fn"]],
        },
        {
            "id": "analysis_test_get_fn",
            "type": "function",
            "z": tab_id,
            "name": "Return test events",
            "func": get_events_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 520,
            "wires": [["analysis_test_http_res"]],
        },
        {
            "id": "analysis_test_reset_in",
            "type": "http in",
            "z": tab_id,
            "name": "POST /__test/reset",
            "url": "/__test/reset",
            "method": "post",
            "upload": False,
            "skipBodyParsing": False,
            "x": 150,
            "y": 580,
            "wires": [["analysis_test_reset_fn"]],
        },
        {
            "id": "analysis_test_reset_fn",
            "type": "function",
            "z": tab_id,
            "name": "Reset test buckets",
            "func": reset_code,
            "outputs": 1,
            "noerr": 0,
            "libs": [],
            "x": 420,
            "y": 580,
            "wires": [["analysis_test_http_res"]],
        },
        {
            "id": "analysis_test_http_res",
            "type": "http response",
            "z": tab_id,
            "name": "Test HTTP response",
            "statusCode": "",
            "headers": {"content-type": "application/json; charset=utf-8"},
            "x": 700,
            "y": 560,
            "wires": [],
        },
    ]

    if household_alerts_out_id:
        nodes.extend([
            {
                "id": "analysis_test_household_in",
                "type": "link in",
                "z": tab_id,
                "name": "Test household alerts in",
                "links": [household_alerts_out_id],
                "x": 150,
                "y": 260,
                "wires": [["analysis_test_household_cap"]],
            },
            {
                "id": "analysis_test_household_cap",
                "type": "function",
                "z": tab_id,
                "name": "Capture household alerts",
                "func": _capture_code("householdEvents"),
                "outputs": 1,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 260,
                "wires": [[]],
            },
        ])

    if prolonged_alerts_out_id:
        nodes.extend([
            {
                "id": "analysis_test_prolonged_in",
                "type": "link in",
                "z": tab_id,
                "name": "Test prolonged alerts in",
                "links": [prolonged_alerts_out_id],
                "x": 150,
                "y": 320,
                "wires": [["analysis_test_prolonged_cap"]],
            },
            {
                "id": "analysis_test_prolonged_cap",
                "type": "function",
                "z": tab_id,
                "name": "Capture prolonged alerts",
                "func": _capture_code("prolongedEvents"),
                "outputs": 1,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 320,
                "wires": [[]],
            },
        ])

    if live_readings_out_id:
        nodes.extend([
            {
                "id": "analysis_test_dash_in",
                "type": "link in",
                "z": tab_id,
                "name": "Test dashboard in",
                "links": [live_readings_out_id],
                "x": 150,
                "y": 380,
                "wires": [["analysis_test_dash_cap"]],
            },
            {
                "id": "analysis_test_dash_cap",
                "type": "function",
                "z": tab_id,
                "name": "Capture dashboard",
                "func": dash_capture_code,
                "outputs": 1,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 380,
                "wires": [[]],
            },
        ])

    if storage_out_id:
        nodes.extend([
            {
                "id": "analysis_test_storage_in",
                "type": "link in",
                "z": tab_id,
                "name": "Test storage in",
                "links": [storage_out_id],
                "x": 150,
                "y": 440,
                "wires": [["analysis_test_storage_cap"]],
            },
            {
                "id": "analysis_test_storage_cap",
                "type": "function",
                "z": tab_id,
                "name": "Capture storage",
                "func": storage_capture_code,
                "outputs": 1,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 440,
                "wires": [[]],
            },
        ])

    if cfg_in_id and cfg_status_out_id:
        nodes.extend([
            {
                "id": "analysis_test_cfg_status_in",
                "type": "link in",
                "z": tab_id,
                "name": "Test cfg status in",
                "links": [cfg_status_out_id],
                "x": 700,
                "y": 80,
                "wires": [["analysis_test_cfg_status_cap"]],
            },
            {
                "id": "analysis_test_cfg_status_cap",
                "type": "function",
                "z": tab_id,
                "name": "Capture cfg status",
                "func": _capture_code("configStatusEvents"),
                "outputs": 1,
                "noerr": 0,
                "libs": [],
                "x": 920,
                "y": 80,
                "wires": [[]],
            },
            {
                "id": "analysis_test_cfg_in",
                "type": "http in",
                "z": tab_id,
                "name": "POST /__test/config",
                "url": "/__test/config",
                "method": "post",
                "upload": False,
                "skipBodyParsing": False,
                "x": 150,
                "y": 640,
                "wires": [["analysis_test_cfg_fn"]],
            },
            {
                "id": "analysis_test_cfg_fn",
                "type": "function",
                "z": tab_id,
                "name": "Inject config",
                "func": inject_cfg_code,
                "outputs": 2,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 640,
                "wires": [["analysis_test_http_res"], ["analysis_test_cfg_out"]],
            },
            {
                "id": "analysis_test_cfg_out",
                "type": "link out",
                "z": tab_id,
                "name": "Test cfg out",
                "mode": "link",
                "links": [cfg_in_id],
                "x": 700,
                "y": 660,
                "wires": [],
            },
        ])

    if prepare_node_id:
        nodes.extend([
            {
                "id": "analysis_test_trigger_in",
                "type": "http in",
                "z": tab_id,
                "name": "POST /__test/trigger-poll",
                "url": "/__test/trigger-poll",
                "method": "post",
                "upload": False,
                "skipBodyParsing": False,
                "x": 160,
                "y": 700,
                "wires": [["analysis_test_trigger_fn"]],
            },
            {
                "id": "analysis_test_trigger_fn",
                "type": "function",
                "z": tab_id,
                "name": "Trigger poll",
                "func": trigger_poll_code,
                "outputs": 2,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 700,
                "wires": [["analysis_test_http_res"], [prepare_node_id]],
            },
        ])

    if response_node_id:
        nodes.extend([
            {
                "id": "analysis_test_late_in",
                "type": "http in",
                "z": tab_id,
                "name": "POST /__test/inject-late",
                "url": "/__test/inject-late",
                "method": "post",
                "upload": False,
                "skipBodyParsing": False,
                "x": 160,
                "y": 760,
                "wires": [["analysis_test_late_fn"]],
            },
            {
                "id": "analysis_test_late_fn",
                "type": "function",
                "z": tab_id,
                "name": "Inject late response",
                "func": inject_late_code,
                "outputs": 2,
                "noerr": 0,
                "libs": [],
                "x": 420,
                "y": 760,
                "wires": [["analysis_test_http_res"], [response_node_id]],
            },
        ])

    return nodes


class _IsolatedNodeRedRuntime:
    """Manage one isolated Node-RED subprocess bound to 127.0.0.1."""

    def __init__(self, combined_flows: list[dict[str, Any]], prefix: str) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix=prefix))
        self.port = _find_free_port()
        self.log_path = self.temp_dir / "nodered.log"
        flows_file = self.temp_dir / "flows.json"
        flows_file.write_text(json.dumps(combined_flows, indent=2), encoding="utf-8")

        settings_js = (
            "module.exports = {\n"
            f"    uiPort: {self.port},\n"
            '    uiHost: "127.0.0.1",\n'
            '    flowFile: "flows.json",\n'
            '    credentialSecret: "analysis-polling-test-secret",\n'
            "    editorTheme: { tours: false },\n"
            '    logging: { console: { level: "warn", metrics: false, audit: false } }\n'
            "};\n"
        )
        (self.temp_dir / "settings.js").write_text(settings_js, encoding="utf-8")

        self._log_handle = self.log_path.open("w", encoding="utf-8")
        env = os.environ.copy()
        env["NODE_RED_ENABLE_PROJECTS"] = "false"

        self.process = subprocess.Popen(
            ["node", str(NODE_RED_ENTRY), "--userDir", str(self.temp_dir), str(flows_file)],
            cwd=str(NODE_RED_DIR),
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        self._wait_ready(timeout_s=30.0)

    def _wait_ready(self, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                log_text = self.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(
                    f"Node-RED exited early (code {self.process.returncode}). Logs:\n{log_text}"
                )
            try:
                status, _ = self.http_request("GET", "/__test/events")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.12)
        log_text = self.log_path.read_text(encoding="utf-8", errors="replace")
        raise TimeoutError(f"Node-RED not ready within {timeout_s}s. Logs:\n{log_text}")

    def http_request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, raw
        finally:
            conn.close()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self._log_handle.close()
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)


class AnalysisPollingFlowTests(unittest.TestCase):
    """Deterministic integration tests (P01-P32, P37-P50) across all seven standalone Node-RED flows."""

    mock_server: MockAnalysisServer
    runtime: _IsolatedNodeRedRuntime

    @classmethod
    def setUpClass(cls) -> None:
        for path in (
            INGESTION_FLOW_PATH,
            ROUTING_FLOW_PATH,
            AGGREGATION_FLOW_PATH,
            HOUSEHOLD_ALERTS_FLOW_PATH,
            PROLONGED_FLOW_PATH,
            CONFIGURATION_FLOW_PATH,
            ANALYSIS_POLLING_FLOW_PATH,
            NODE_RED_ENTRY,
        ):
            if not path.is_file():
                raise FileNotFoundError(f"Required file not found: {path}")

        cls.mock_server = MockAnalysisServer()
        cls.mock_server.start()
        mock_url = f"http://127.0.0.1:{cls.mock_server.port}/analysis"

        ingestion_nodes = json.loads(INGESTION_FLOW_PATH.read_text(encoding="utf-8"))
        routing_nodes = json.loads(ROUTING_FLOW_PATH.read_text(encoding="utf-8"))
        aggregation_nodes = json.loads(AGGREGATION_FLOW_PATH.read_text(encoding="utf-8"))
        household_nodes = json.loads(HOUSEHOLD_ALERTS_FLOW_PATH.read_text(encoding="utf-8"))
        prolonged_nodes = json.loads(PROLONGED_FLOW_PATH.read_text(encoding="utf-8"))
        config_nodes = json.loads(CONFIGURATION_FLOW_PATH.read_text(encoding="utf-8"))
        analysis_nodes = _patch_analysis_flow_for_test(
            json.loads(ANALYSIS_POLLING_FLOW_PATH.read_text(encoding="utf-8")),
            mock_url=mock_url,
            timeout_ms=350,
            disable_auto_poll=True,
        )

        analysis_out = next(
            (n for n in analysis_nodes if n.get("type") == "link out" and n.get("name") == "Analysis out"),
            None,
        )
        status_out = next(
            (n for n in analysis_nodes if n.get("type") == "link out" and n.get("name") == "Analysis status out"),
            None,
        )
        household_out = next((n for n in household_nodes if n.get("id") == "household_alert_alerts_out"), None)
        prolonged_out = next((n for n in prolonged_nodes if n.get("id") == "duration_alerts_out"), None)
        live_readings_out = next((n for n in aggregation_nodes if n.get("id") == "aggregation_live_readings_out"), None)
        storage_out = next((n for n in routing_nodes if n.get("id") == "routing_storage_out"), None)
        cfg_in = next((n for n in config_nodes if n.get("id") == "config_in"), None)
        cfg_status_out = next((n for n in config_nodes if n.get("id") == "config_status_out"), None)

        if not (
            analysis_out
            and status_out
            and household_out
            and prolonged_out
            and live_readings_out
            and storage_out
            and cfg_in
            and cfg_status_out
        ):
            raise AssertionError("Required Link nodes not found across standalone flow exports")

        analysis_out["links"] = list(analysis_out.get("links") or []) + ["analysis_test_analysis_in"]
        status_out["links"] = list(status_out.get("links") or []) + ["analysis_test_status_in"]
        household_out["links"] = list(household_out.get("links") or []) + ["analysis_test_household_in"]
        prolonged_out["links"] = list(prolonged_out.get("links") or []) + ["analysis_test_prolonged_in"]
        live_readings_out["links"] = list(live_readings_out.get("links") or []) + ["analysis_test_dash_in"]
        storage_out["links"] = list(storage_out.get("links") or []) + ["analysis_test_storage_in"]
        cfg_in["links"] = list(cfg_in.get("links") or []) + ["analysis_test_cfg_out"]
        cfg_status_out["links"] = list(cfg_status_out.get("links") or []) + ["analysis_test_cfg_status_in"]

        # Tap diagnostics outputs if present (stub won't have them yet during TDD RED).
        for node in analysis_nodes:
            if node.get("id") == "analysis_handle_response" and isinstance(node.get("wires"), list) and len(node["wires"]) >= 3:
                node["wires"][2] = list(node["wires"][2]) + ["analysis_test_diag_cap"]
            if node.get("id") == "analysis_handle_error" and isinstance(node.get("wires"), list) and len(node["wires"]) >= 2:
                node["wires"][1] = list(node["wires"][1]) + ["analysis_test_diag_cap"]

        has_prepare = any(n.get("id") == "analysis_prepare" for n in analysis_nodes)
        has_response = any(n.get("id") == "analysis_handle_response" for n in analysis_nodes)

        combined_flows = (
            ingestion_nodes
            + routing_nodes
            + aggregation_nodes
            + household_nodes
            + prolonged_nodes
            + config_nodes
            + analysis_nodes
            + _build_polling_test_harness(
                analysis_out_id=analysis_out["id"],
                status_out_id=status_out["id"],
                household_alerts_out_id=household_out["id"],
                prolonged_alerts_out_id=prolonged_out["id"],
                live_readings_out_id=live_readings_out["id"],
                storage_out_id=storage_out["id"],
                cfg_in_id=cfg_in["id"],
                cfg_status_out_id=cfg_status_out["id"],
                prepare_node_id="analysis_prepare" if has_prepare else None,
                response_node_id="analysis_handle_response" if has_response else None,
            )
        )
        cls.runtime = _IsolatedNodeRedRuntime(combined_flows, prefix="analysis-polling-test-")

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "runtime", None) is not None:
            cls.runtime.stop()
        if getattr(cls, "mock_server", None) is not None:
            cls.mock_server.stop()

    def setUp(self) -> None:
        self.mock_server.start()
        self.mock_server.reset()
        # Reset isolated alert engine and polling contexts via Node-RED Admin Context API.
        for ctx_path in (
            "/context/node/household_alert_evaluate/householdAlertState",
            "/context/node/duration_evaluate/prolongedUsageState",
            "/context/flow/tab_analysis_polling/analysisPollState",
        ):
            status, body = self.runtime.http_request("DELETE", ctx_path)
            self.assertIn(status, (200, 204, 404), f"Failed to clear {ctx_path}: {status} {body}")

        # Restore default alertConfig.
        default_cfg = json.dumps({
            "payload": {"powerThresholdW": 2000, "airconDurationMin": 240, "lightsDurationMin": 180}
        }).encode("utf-8")
        self.runtime.http_request(
            "POST", "/__test/config", body=default_cfg, headers={"Content-Type": "application/json"}
        )
        time.sleep(0.05)

        status, _ = self.runtime.http_request(
            "POST", "/__test/reset", body=b"{}", headers={"Content-Type": "application/json"}
        )
        self.assertEqual(status, 200)

    def _get_state(self) -> dict[str, Any]:
        status, body = self.runtime.http_request("GET", "/__test/events")
        self.assertEqual(status, 200, f"GET /__test/events failed: {status} {body}")
        return json.loads(body)

    def _trigger_poll(self, *, wait_for_status: bool = True, timeout_s: float = 3.0) -> dict[str, Any]:
        before_status = len(self._get_state()["status"])
        status, body = self.runtime.http_request(
            "POST", "/__test/trigger-poll", body=b"{}", headers={"Content-Type": "application/json"}
        )
        self.assertEqual(status, 202, f"Trigger poll failed (flow stub?): {status} {body}")
        if not wait_for_status:
            return self._get_state()

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            state = self._get_state()
            if len(state["status"]) > before_status:
                time.sleep(0.06)
                return self._get_state()
            time.sleep(0.02)
        self.fail("Timed out waiting for analysis availability status event")
        return {}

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
        status, body = self.runtime.http_request(
            "POST",
            "/readings?mode=live",
            body=json.dumps(batch).encode("utf-8"),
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
        self.fail(f"Dashboard snapshot did not arrive for {timestamp}")
        return {}

    # ------------------------------------------------------------------
    # Valid responses (P01 - P10)
    # ------------------------------------------------------------------

    def test_p01_valid_analysis_response_reaches_analysis_out(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(state["analysis"][0]["payload"], VALID_ANALYSIS)

    def test_p02_valid_response_publishes_available_true(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state = self._trigger_poll()
        self.assertEqual(len(state["status"]), 1)
        self.assertEqual(state["status"][0]["payload"], {"available": True})

    def test_p03_zero_cost_response_remains_valid(self) -> None:
        payload = {"cost": 0, "peakHour": "14:00", "tip": "No electricity consumption recorded today.", "forecast": 12.5}
        self.mock_server.configure(status=200, json_body=payload)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(state["analysis"][0]["payload"]["cost"], 0)
        self.assertEqual(state["status"][0]["payload"], {"available": True})

    def test_p04_null_forecast_remains_valid(self) -> None:
        payload = {"cost": 3.85, "peakHour": "22:00", "tip": "Reduce aircon runtime.", "forecast": None}
        self.mock_server.configure(status=200, json_body=payload)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertIsNone(state["analysis"][0]["payload"]["forecast"])
        self.assertEqual(state["status"][0]["payload"], {"available": True})

    def test_p05_zero_forecast_remains_valid(self) -> None:
        payload = {"cost": 0, "peakHour": "N/A", "tip": "No consumption recorded.", "forecast": 0}
        self.mock_server.configure(status=200, json_body=payload)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(state["analysis"][0]["payload"]["forecast"], 0)
        self.assertNotIsInstance(state["analysis"][0]["payload"]["forecast"], bool)
        self.assertEqual(state["status"][0]["payload"], {"available": True})

    def test_p06_na_peak_hour_remains_valid(self) -> None:
        payload = {"cost": 0, "peakHour": "N/A", "tip": "No readings available", "forecast": None}
        self.mock_server.configure(status=200, json_body=payload)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(state["analysis"][0]["payload"]["peakHour"], "N/A")

    def test_p07_empty_dataset_distinguishable_from_failure(self) -> None:
        # Empty dataset: valid 200 -> available=True and analysis forwarded.
        self.mock_server.configure(status=200, json_body=EMPTY_DATASET_ANALYSIS)
        state_empty = self._trigger_poll()
        self.assertEqual(len(state_empty["analysis"]), 1)
        self.assertEqual(state_empty["analysis"][0]["payload"], EMPTY_DATASET_ANALYSIS)
        self.assertEqual(state_empty["status"][-1]["payload"], {"available": True})

        # Service failure: 503 -> available=False and NO new analysis forwarded.
        self.mock_server.configure(status=503, json_body={"error": "Database unavailable"})
        state_fail = self._trigger_poll()
        self.assertEqual(len(state_fail["analysis"]), 1)
        self.assertEqual(state_fail["status"][-1]["payload"], {"available": False})

    def test_p08_numeric_values_remain_numeric(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state = self._trigger_poll()
        out = state["analysis"][0]["payload"]
        self.assertIsInstance(out["cost"], (int, float))
        self.assertNotIsInstance(out["cost"], bool)
        self.assertIsInstance(out["forecast"], (int, float))
        self.assertNotIsInstance(out["forecast"], bool)
        self.assertEqual(out["cost"], 8.75)
        self.assertEqual(out["forecast"], 120.0)

    def test_p09_additional_metadata_safely_excluded(self) -> None:
        with_meta = dict(VALID_ANALYSIS)
        with_meta["generatedAt"] = "2026-12-25T10:00:00Z"
        with_meta["tariffRmPerKwh"] = 0.50
        with_meta["debug"] = {"rows": 14760}
        self.mock_server.configure(status=200, json_body=with_meta)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(set(state["analysis"][0]["payload"].keys()), {"cost", "peakHour", "tip", "forecast"})
        self.assertEqual(state["analysis"][0]["payload"], VALID_ANALYSIS)

    def test_p10_exactly_one_result_and_one_status_per_successful_request(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual(len(state["status"]), 1)
        self.assertFalse(state["analysis"][0]["hasReq"])
        self.assertFalse(state["analysis"][0]["hasRes"])
        self.assertFalse(state["analysis"][0]["hasHeaders"])
        self.assertFalse(state["analysis"][0]["hasCookies"])
        self.assertFalse(state["status"][0]["hasReq"])
        self.assertFalse(state["status"][0]["hasRes"])
        # Confirm GET without request body.
        stats = self.mock_server.snapshot_stats()
        self.assertEqual(stats["methods_seen"], ["GET"])
        self.assertEqual(stats["paths_seen"], ["/analysis"])
        self.assertEqual(stats["bodies_seen"], [b""])

    # ------------------------------------------------------------------
    # Invalid response validation (P11 - P24)
    # ------------------------------------------------------------------

    def _assert_invalid_body_rejected(self, *, json_body: Any = None, raw_body: str | None = None) -> None:
        before_analysis = len(self._get_state()["analysis"])
        before_status = len(self._get_state()["status"])
        self.mock_server.configure(status=200, json_body=json_body, raw_body=raw_body)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), before_analysis, "Invalid payload must never reach Analysis out")
        self.assertEqual(len(state["status"]), before_status + 1, "Expected exactly one unavailable status")
        self.assertEqual(state["status"][-1]["payload"], {"available": False})

    def test_p11_missing_cost(self) -> None:
        bad = {k: v for k, v in VALID_ANALYSIS.items() if k != "cost"}
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p12_missing_peak_hour(self) -> None:
        bad = {k: v for k, v in VALID_ANALYSIS.items() if k != "peakHour"}
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p13_missing_tip(self) -> None:
        bad = {k: v for k, v in VALID_ANALYSIS.items() if k != "tip"}
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p14_missing_forecast(self) -> None:
        bad = {k: v for k, v in VALID_ANALYSIS.items() if k != "forecast"}
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p15_negative_cost(self) -> None:
        bad = dict(VALID_ANALYSIS, cost=-0.01)
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p16_numeric_string_cost(self) -> None:
        bad = dict(VALID_ANALYSIS, cost="8.75")
        self._assert_invalid_body_rejected(json_body=bad)

    def test_p17_boolean_monetary_value(self) -> None:
        self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, cost=True))
        self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, forecast=False))

    def test_p18_invalid_peak_hour(self) -> None:
        for invalid_peak in ("24:00", "25:00", "9:00", "22:30", "n/a", "", 22, None):
            self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, peakHour=invalid_peak))

    def test_p19_empty_tip(self) -> None:
        for empty_tip in ("", "   \t\n  ", None, 123):
            self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, tip=empty_tip))

    def test_p20_invalid_forecast_type(self) -> None:
        for bad_forecast in ("120.00", {}, [], True):
            self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, forecast=bad_forecast))

    def test_p21_negative_forecast(self) -> None:
        self._assert_invalid_body_rejected(json_body=dict(VALID_ANALYSIS, forecast=-5.0))

    def test_p22_malformed_json(self) -> None:
        self._assert_invalid_body_rejected(raw_body="{cost: 8.75, broken")

    def test_p23_empty_response(self) -> None:
        self._assert_invalid_body_rejected(raw_body="")

    def test_p24_unexpected_array_response(self) -> None:
        self._assert_invalid_body_rejected(json_body=[VALID_ANALYSIS])

    # ------------------------------------------------------------------
    # HTTP failure handling (P25 - P32)
    # ------------------------------------------------------------------

    def test_p25_http_400(self) -> None:
        self.mock_server.configure(status=400, json_body={"error": "bad request"})
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])

    def test_p26_http_404(self) -> None:
        self.mock_server.configure(status=404, json_body={"error": "not found"})
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])

    def test_p27_http_500(self) -> None:
        self.mock_server.configure(status=500, json_body={"error": "internal server error"})
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])

    def test_p28_http_503(self) -> None:
        self.mock_server.configure(status=503, json_body={"error": "database unavailable"})
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])

    def test_p29_connection_refused(self) -> None:
        self.mock_server.stop()
        try:
            state = self._trigger_poll()
            self.assertEqual(len(state["analysis"]), 0)
            self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])
        finally:
            self.mock_server.start()

    def test_p30_request_exceeds_timeout(self) -> None:
        # Test copy uses 350ms timeout; mock sleeps 1.2s.
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=1.2)
        t0 = time.monotonic()
        state = self._trigger_poll(timeout_s=3.0)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, f"Expected timeout well under 1.2s server delay, took {elapsed:.2f}s")
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}])

    def test_p31_error_responses_never_reach_analysis_out(self) -> None:
        for code in (400, 404, 500, 503):
            self.mock_server.configure(status=code, json_body=VALID_ANALYSIS)
            self._trigger_poll()
        self.mock_server.configure(status=200, raw_body="not-json")
        self._trigger_poll()
        self.mock_server.stop()
        try:
            self._trigger_poll()
        finally:
            self.mock_server.start()
        state = self._get_state()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual(len(state["status"]), 6)

    def test_p32_each_failure_emits_exactly_one_unavailable_status(self) -> None:
        self.mock_server.configure(status=500, json_body={"error": "err"})
        self._trigger_poll()
        self.mock_server.configure(status=503, json_body={"error": "db"})
        self._trigger_poll()
        self.mock_server.configure(status=200, raw_body="")
        self._trigger_poll()
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=1.0)
        self._trigger_poll()
        self.mock_server.stop()
        try:
            self._trigger_poll()
        finally:
            self.mock_server.start()
        time.sleep(0.15)
        state = self._get_state()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual(len(state["status"]), 5)
        self.assertTrue(all(s["payload"] == {"available": False} for s in state["status"]))

    # ------------------------------------------------------------------
    # Concurrency, lock release, stale responses & recovery (P37 - P43)
    # ------------------------------------------------------------------

    def test_p37_overlapping_requests_are_prevented(self) -> None:
        # 220ms delay < 350ms test timeout so first request completes normally while 3 rapid ticks overlap.
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=0.22)
        self._trigger_poll(wait_for_status=False)
        time.sleep(0.03)
        self._trigger_poll(wait_for_status=False)
        time.sleep(0.03)
        self._trigger_poll(wait_for_status=False)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if len(self._get_state()["status"]) >= 1:
                break
            time.sleep(0.02)
        time.sleep(0.12)

        stats = self.mock_server.snapshot_stats()
        self.assertEqual(stats["request_count"], 1, f"Expected 1 HTTP request, saw {stats['request_count']}")
        self.assertEqual(stats["max_concurrent"], 1)

    def test_p38_skipped_intervals_produce_no_false_failure_notifications(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=0.22)
        self._trigger_poll(wait_for_status=False)
        time.sleep(0.03)
        self._trigger_poll(wait_for_status=False)
        time.sleep(0.03)
        self._trigger_poll(wait_for_status=False)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if len(self._get_state()["status"]) >= 1:
                break
            time.sleep(0.02)
        time.sleep(0.12)

        state = self._get_state()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": True}])

    def test_p39_successful_completion_releases_request_lock(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        self._trigger_poll()
        second = dict(VALID_ANALYSIS, cost=12.34)
        self.mock_server.configure(status=200, json_body=second)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 2)
        self.assertEqual(state["analysis"][1]["payload"]["cost"], 12.34)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": True}, {"available": True}])

    def test_p40_http_errors_release_request_lock(self) -> None:
        self.mock_server.configure(status=503, json_body={"error": "down"})
        self._trigger_poll()
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}, {"available": True}])

    def test_p41_timeout_releases_request_lock(self) -> None:
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=0.8)
        self._trigger_poll()
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=0.0)
        state = self._trigger_poll()
        self.assertEqual(len(state["analysis"]), 1)
        self.assertEqual([s["payload"] for s in state["status"]], [{"available": False}, {"available": True}])

    def test_p42_late_responses_cannot_overwrite_newer_results(self) -> None:
        # Complete request #1 (cost 10.0) and request #2 (cost 25.0).
        self.mock_server.configure(status=200, json_body=dict(VALID_ANALYSIS, cost=10.0))
        self._trigger_poll()
        self.mock_server.configure(status=200, json_body=dict(VALID_ANALYSIS, cost=25.0))
        self._trigger_poll()

        # Inject a late response carrying stale requestId=1 with cost=99.99.
        stale_body = json.dumps({
            "requestId": 1,
            "statusCode": 200,
            "body": json.dumps(dict(VALID_ANALYSIS, cost=99.99)),
        }).encode("utf-8")
        status, _ = self.runtime.http_request(
            "POST", "/__test/inject-late", body=stale_body, headers={"Content-Type": "application/json"}
        )
        self.assertEqual(status, 202)
        time.sleep(0.1)

        state = self._get_state()
        self.assertEqual([a["payload"]["cost"] for a in state["analysis"]], [10.0, 25.0])
        self.assertEqual(len(state["status"]), 2)

        # Also verify a stale response arriving during an active request #3 cannot release #3's lock.
        self.mock_server.configure(status=200, json_body=dict(VALID_ANALYSIS, cost=30.0), delay_s=0.22)
        self._trigger_poll(wait_for_status=False)
        time.sleep(0.04)
        self.runtime.http_request(
            "POST", "/__test/inject-late", body=stale_body, headers={"Content-Type": "application/json"}
        )
        time.sleep(0.02)
        # Concurrent poll while #3 is still in flight must STILL be skipped!
        self._trigger_poll(wait_for_status=False)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if len(self._get_state()["status"]) >= 3:
                break
            time.sleep(0.02)
        time.sleep(0.1)

        final_state = self._get_state()
        self.assertEqual([a["payload"]["cost"] for a in final_state["analysis"]], [10.0, 25.0, 30.0])
        self.assertEqual(self.mock_server.snapshot_stats()["request_count"], 3)

    def test_p43_polling_resumes_after_unavailable_service_recovers(self) -> None:
        self.mock_server.stop()
        state_down = self._trigger_poll()
        self.assertEqual([s["payload"] for s in state_down["status"]], [{"available": False}])
        self.assertEqual(len(state_down["analysis"]), 0)

        self.mock_server.start()
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state_up = self._trigger_poll()
        self.assertEqual([s["payload"] for s in state_up["status"]], [{"available": False}, {"available": True}])
        self.assertEqual(len(state_up["analysis"]), 1)
        self.assertEqual(state_up["analysis"][0]["payload"], VALID_ANALYSIS)

    # ------------------------------------------------------------------
    # Integration isolation tests (P44 - P49)
    # ------------------------------------------------------------------

    def test_p44_live_reading_ingestion_continues_while_analysis_unavailable(self) -> None:
        self.mock_server.stop()
        try:
            self._trigger_poll()
            batch = _live_batch("2026-12-22T12:00:00Z", fridge=150, aircon=700, lights=80)
            status, body = self.runtime.http_request(
                "POST",
                "/readings?mode=live",
                body=json.dumps(batch).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"status": "accepted", "count": 5})
            # Drain downstream pipeline so the async live tick completes before setUp() resets context.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(self._get_state()["dashboard"]) < 1:
                time.sleep(0.02)
            time.sleep(0.05)
        finally:
            self.mock_server.start()

    def test_p45_household_alerts_continue_during_analysis_failures(self) -> None:
        self.mock_server.configure(status=503, json_body={"error": "db locked"})
        self._trigger_poll()
        state1 = self._post_live("2026-12-22T12:00:00Z", fridge=150, kettle=2200, lights=80)  # 2430 W > 2000 W
        self.assertEqual(len(state1["household"]), 1)
        self.assertEqual(state1["household"][0]["payload"]["state"], "active")

        state2 = self._post_live("2026-12-22T12:02:00Z", fridge=150, lights=80)  # 230 W <= 1800 W
        self.assertEqual(len(state2["household"]), 2)
        self.assertEqual(state2["household"][1]["payload"]["state"], "recovered")

    def test_p46_prolonged_usage_monitoring_continues_during_service_failures(self) -> None:
        self.mock_server.stop()
        try:
            self._trigger_poll()
            self._post_live("2026-12-22T10:00:00Z", aircon=700)
            state_on = self._post_live("2026-12-22T14:00:00Z", aircon=700)
            self.assertEqual(len(state_on["prolonged"]), 1)
            self.assertEqual(state_on["prolonged"][0]["payload"]["rule"], "aircon")
            self.assertEqual(state_on["prolonged"][0]["payload"]["state"], "active")

            state_off = self._post_live("2026-12-22T14:02:00Z", aircon=0)
            self.assertEqual(len(state_off["prolonged"]), 2)
            self.assertEqual(state_off["prolonged"][1]["payload"]["state"], "recovered")
        finally:
            self.mock_server.start()

    def test_p47_dashboard_aggregation_and_storage_routing_unaffected(self) -> None:
        self.mock_server.configure(status=500, json_body={"error": "boom"})
        self._trigger_poll()
        state = self._post_live("2026-12-22T12:00:00Z", fridge=150, aircon=1300, lights=80)
        self.assertEqual(len(state["dashboard"]), 1)
        self.assertEqual(state["dashboard"][0]["totalWatts"], 1530)
        self.assertEqual(len(state["storage"]), 1)
        self.assertEqual(state["storage"][0], {"mode": "live", "readingCount": 5})

    def test_p48_configuration_edits_remain_functional_during_service_failures(self) -> None:
        self.mock_server.stop()
        try:
            self._trigger_poll()
            target = {"powerThresholdW": 1700, "airconDurationMin": 120, "lightsDurationMin": 90}
            status, _ = self.runtime.http_request(
                "POST",
                "/__test/config",
                body=json.dumps({"payload": target}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 202)
            time.sleep(0.1)
            state = self._get_state()
            self.assertEqual(state["globalConfig"], target)
            self.assertEqual(len(state["configStatus"]), 1)
            self.assertTrue(state["configStatus"][0]["payload"]["accepted"])
        finally:
            self.mock_server.start()

    def test_p49_historical_preload_does_not_trigger_unscheduled_analysis_calls(self) -> None:
        hist_batch = _live_batch("2026-12-21T00:00:00Z", fridge=150, aircon=0, lights=0)
        status, body = self.runtime.http_request(
            "POST",
            "/readings?mode=historical",
            body=json.dumps(hist_batch).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, body)
        time.sleep(0.15)
        self.assertEqual(self.mock_server.snapshot_stats()["request_count"], 0)
        state = self._get_state()
        self.assertEqual(len(state["analysis"]), 0)
        self.assertEqual(len(state["status"]), 0)
        self.assertEqual(len(state["storage"]), 1)
        self.assertEqual(state["storage"][0]["mode"], "historical")

    # ------------------------------------------------------------------
    # Complete demonstration sequence (P50)
    # ------------------------------------------------------------------

    def test_p50_complete_demonstration_sequence(self) -> None:
        # 1. Analysis service returns valid cost and forecast.
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS)
        state1 = self._trigger_poll()
        self.assertEqual(len(state1["analysis"]), 1)
        self.assertEqual(state1["analysis"][0]["payload"], VALID_ANALYSIS)
        self.assertEqual([s["payload"]["available"] for s in state1["status"]], [True])

        # 2. Analysis service returns HTTP 503.
        self.mock_server.configure(status=503, json_body={"error": "storage unavailable"})
        state2 = self._trigger_poll()
        self.assertEqual(len(state2["analysis"]), 1)
        self.assertEqual([s["payload"]["available"] for s in state2["status"]], [True, False])

        # 3. Service becomes unreachable.
        self.mock_server.stop()
        state3 = self._trigger_poll()
        self.assertEqual(len(state3["analysis"]), 1)
        self.assertEqual([s["payload"]["available"] for s in state3["status"]], [True, False, False])

        # 4-5. Live household consumption exceeds 2000 W -> household alert generated independently.
        state4 = self._post_live("2026-12-22T17:32:00Z", fridge=150, lights=80, kettle=2200)  # 2430 W
        self.assertEqual(len(state4["household"]), 1)
        self.assertEqual(state4["household"][0]["payload"]["rule"], "household")
        self.assertEqual(state4["household"][0]["payload"]["state"], "active")
        self.assertEqual(state4["dashboard"][-1]["totalWatts"], 2430)

        # 6-8. Analysis service resumes with valid zero-cost response -> available=true and Analysis out forwards it.
        self.mock_server.start()
        self.mock_server.configure(status=200, json_body=EMPTY_DATASET_ANALYSIS)
        state5 = self._trigger_poll()

        availability_seq = [s["payload"]["available"] for s in state5["status"]]
        self.assertEqual(availability_seq, [True, False, False, True])
        self.assertEqual(availability_seq.count(True), 2)
        self.assertEqual(availability_seq.count(False), 2)
        self.assertEqual(len(state5["analysis"]), 2)
        self.assertEqual(state5["analysis"][0]["payload"], VALID_ANALYSIS)
        self.assertEqual(state5["analysis"][1]["payload"], EMPTY_DATASET_ANALYSIS)
        self.assertEqual(len(state5["household"]), 1)


class AnalysisPollingProductionTimingTests(unittest.TestCase):
    """Real production-timing verification (P33-P36): unmodified 10s interval and 5s timeout."""

    mock_server: MockAnalysisServer
    runtime: _IsolatedNodeRedRuntime

    @classmethod
    def setUpClass(cls) -> None:
        cls.mock_server = MockAnalysisServer()
        cls.mock_server.start()
        mock_url = f"http://127.0.0.1:{cls.mock_server.port}/analysis"

        # Patch ONLY the endpoint URL to localhost mock port; preserve production 10s repeat & 5000ms timeout!
        raw_nodes = json.loads(ANALYSIS_POLLING_FLOW_PATH.read_text(encoding="utf-8"))
        patched_nodes = _patch_analysis_flow_for_test(
            raw_nodes,
            mock_url=mock_url,
            timeout_ms=None,
            disable_auto_poll=False,
        )

        analysis_out = next(
            (n for n in patched_nodes if n.get("type") == "link out" and n.get("name") == "Analysis out"),
            None,
        )
        status_out = next(
            (n for n in patched_nodes if n.get("type") == "link out" and n.get("name") == "Analysis status out"),
            None,
        )
        if not (analysis_out and status_out):
            raise AssertionError("Analysis Link Out nodes not found")

        analysis_out["links"] = list(analysis_out.get("links") or []) + ["analysis_test_analysis_in"]
        status_out["links"] = list(status_out.get("links") or []) + ["analysis_test_status_in"]

        has_prepare = any(n.get("id") == "analysis_prepare" for n in patched_nodes)
        combined = patched_nodes + _build_polling_test_harness(
            analysis_out_id=analysis_out["id"],
            status_out_id=status_out["id"],
            prepare_node_id="analysis_prepare" if has_prepare else None,
        )
        cls.runtime = _IsolatedNodeRedRuntime(combined, prefix="analysis-prod-timing-")

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "runtime", None) is not None:
            cls.runtime.stop()
        if getattr(cls, "mock_server", None) is not None:
            cls.mock_server.stop()

    def _get_state(self) -> dict[str, Any]:
        status, body = self.runtime.http_request("GET", "/__test/events")
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_p33_initial_request_occurs_after_startup(self) -> None:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if self.mock_server.snapshot_stats()["request_count"] >= 1 and len(self._get_state()["status"]) >= 1:
                break
            time.sleep(0.05)
        stats = self.mock_server.snapshot_stats()
        self.assertGreaterEqual(stats["request_count"], 1, "Initial startup analysis poll did not occur")
        state = self._get_state()
        self.assertGreaterEqual(len(state["analysis"]), 1)
        self.assertEqual(state["status"][0]["payload"], {"available": True})

    def test_p34_subsequent_scheduled_requests_occur(self) -> None:
        # Wait for at least 2 automatically scheduled polls (startup + 10s interval).
        deadline = time.monotonic() + 14.0
        while time.monotonic() < deadline:
            if self.mock_server.snapshot_stats()["request_count"] >= 2 and len(self._get_state()["status"]) >= 2:
                break
            time.sleep(0.1)
        stats = self.mock_server.snapshot_stats()
        self.assertGreaterEqual(stats["request_count"], 2, "Second scheduled poll did not occur automatically")
        self.assertGreaterEqual(len(self._get_state()["analysis"]), 2)

    def test_p35_production_settings_use_10_second_polling_interval(self) -> None:
        # Static verification on production analysis_polling.json.
        raw_nodes = json.loads(ANALYSIS_POLLING_FLOW_PATH.read_text(encoding="utf-8"))
        inject_node = next((n for n in raw_nodes if n.get("type") == "inject"), None)
        self.assertIsNotNone(inject_node, "Missing scheduled inject node in analysis_polling.json")
        self.assertEqual(str(inject_node.get("repeat")), "10")
        self.assertTrue(inject_node.get("once"))

        prepare_node = next((n for n in raw_nodes if n.get("id") == "analysis_prepare"), None)
        self.assertIsNotNone(prepare_node, "Missing analysis_prepare node")
        self.assertIn("http://127.0.0.1:5000/analysis", prepare_node.get("func", ""))

        # Experimental timing verification between poll #1 and poll #2.
        deadline = time.monotonic() + 14.0
        while time.monotonic() < deadline:
            if len(self.mock_server.snapshot_stats()["request_times"]) >= 2:
                break
            time.sleep(0.1)
        times = self.mock_server.snapshot_stats()["request_times"]
        self.assertGreaterEqual(len(times), 2)
        interval = times[1] - times[0]
        self.assertGreaterEqual(interval, 8.5, f"Observed polling interval too short: {interval:.2f}s")
        self.assertLessEqual(interval, 12.0, f"Observed polling interval too long: {interval:.2f}s")

    def test_p36_production_request_timeout_is_five_seconds(self) -> None:
        # Static verification on production analysis_polling.json.
        raw_nodes = json.loads(ANALYSIS_POLLING_FLOW_PATH.read_text(encoding="utf-8"))
        prepare_node = next((n for n in raw_nodes if n.get("id") == "analysis_prepare"), None)
        self.assertIsNotNone(prepare_node, "Missing analysis_prepare node")
        self.assertRegex(prepare_node.get("func", ""), r"REQUEST_TIMEOUT_MS\s*=\s*5000\b")

        # Experimental verification: delay mock by 8s, trigger one poll with unmodified 5000ms timeout.
        self.mock_server.configure(status=200, json_body=VALID_ANALYSIS, delay_s=8.0)
        before_status = len(self._get_state()["status"])
        t0 = time.monotonic()
        status, body = self.runtime.http_request(
            "POST", "/__test/trigger-poll", body=b"{}", headers={"Content-Type": "application/json"}
        )
        self.assertEqual(status, 202, body)

        deadline = time.monotonic() + 7.5
        while time.monotonic() < deadline:
            state = self._get_state()
            if len(state["status"]) > before_status:
                elapsed = time.monotonic() - t0
                self.assertEqual(state["status"][-1]["payload"], {"available": False})
                self.assertGreaterEqual(elapsed, 4.2, f"Timeout fired too early: {elapsed:.2f}s")
                self.assertLessEqual(elapsed, 6.8, f"Timeout fired too late: {elapsed:.2f}s")
                return
            time.sleep(0.05)
        self.fail("Unmodified 5-second production request timeout did not fire within 7.5s")


if __name__ == "__main__":
    unittest.main()
