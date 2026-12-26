"""Automated end-to-end system integration tests for the shared Node-RED runtime (I01-I35).

Loads the actual integrated ``node-red/flows.json`` inside an isolated temporary
Node-RED runtime backed by a fresh temporary SQLite database (never touching any
user database). Exercises:
- Structural and Link integrity of the integrated flow (I01-I06, I34-I35).
- Real SQLite persistence, schema/PK deduplication, and daily midnight kWh rollup (I07-I11, I31).
- Dashboard gauge, chart, alert sorting, and configuration round-trip (I12-I22, I33).
- Analysis polling, formatting, zero-cost vs unavailable handling, and recovery (I23-I27, I32).
- Real simulator preload (14,755 rows), first live batch (14,760 rows), and replay (I28-I30).

Run from repository root:
    python -m unittest node-red/tests/test_system_integration.py -v
    python -m unittest discover -s node-red/tests -v
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_RED_DIR = REPO_ROOT / "node-red"
SHARED_FLOWS_PATH = NODE_RED_DIR / "flows.json"
SIMULATOR_DIR = REPO_ROOT / "simulator"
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
    energy_overrides: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    watts = {
        "fridge": fridge,
        "aircon": aircon,
        "lights": lights,
        "washing_machine": washing_machine,
        "kettle": kettle,
    }
    overrides = energy_overrides or {}
    return [
        {
            "appliance": name,
            "timestamp": timestamp,
            "watts": watts[name],
            "energy_kwh": overrides[name] if name in overrides else (0.01 if watts[name] > 0 else 0),
        }
        for name in ("fridge", "aircon", "lights", "washing_machine", "kettle")
    ]


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _LocalMockAnalysisServer:
    """Configurable 127.0.0.1 mock analysis server for deterministic integration tests."""

    def __init__(self) -> None:
        self.port = _find_free_port()
        self._lock = threading.Lock()
        self._server: _ReusableThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.status_code = 200
            self.raw_body = json.dumps(VALID_ANALYSIS).encode("utf-8")
            self.request_count = 0

    def configure(self, *, status: int = 200, json_body: Any = None, raw_body: str | None = None) -> None:
        encoded = raw_body.encode("utf-8") if raw_body is not None else json.dumps(json_body).encode("utf-8")
        with self._lock:
            self.status_code = status
            self.raw_body = encoded

    def start(self) -> None:
        if self._server is not None:
            return
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                with parent._lock:
                    parent.request_count += 1
                    status = parent.status_code
                    body = parent.raw_body
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if body:
                    self.wfile.write(body)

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


def _build_integration_observer_tab() -> list[dict[str, Any]]:
    """Create temporary test-only observers and triggers (never saved into production flows.json)."""
    tab_id = "sys_integration_observer_tab"

    def _cap(bucket: str) -> str:
        return "\n".join([
            f"const list = flow.get('{bucket}') || [];",
            "list.push({",
            "    topic: msg.topic,",
            "    time: msg.time,",
            "    payload: msg.payload === undefined ? undefined : JSON.parse(JSON.stringify(msg.payload))",
            "});",
            f"flow.set('{bucket}', list);",
            "return null;",
        ])

    startup_cfg_cap = "\n".join([
        "const entry = { payload: msg.payload };",
        "if (flow.get('startupCaptured') !== true) {",
        "    const s = flow.get('startupInUse') || [];",
        "    s.push(entry);",
        "    flow.set('startupInUse', s);",
        "}",
        "const list = flow.get('cfgInUse') || [];",
        "list.push(entry);",
        "flow.set('cfgInUse', list);",
        "return null;",
    ])

    startup_status_cap = "\n".join([
        "const entry = { payload: msg.payload };",
        "if (flow.get('startupCaptured') !== true) {",
        "    const s = flow.get('startupStatus') || [];",
        "    s.push(entry);",
        "    flow.set('startupStatus', s);",
        "}",
        "const list = flow.get('cfgStatus') || [];",
        "list.push(entry);",
        "flow.set('cfgStatus', list);",
        "return null;",
    ])

    get_code = "\n".join([
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "const cfg = global.get('alertConfig');",
        "msg.payload = {",
        "    gauge: flow.get('gauge') || [],",
        "    chart: flow.get('chart') || [],",
        "    alertHousehold: flow.get('alertHousehold') || [],",
        "    alertAircon: flow.get('alertAircon') || [],",
        "    alertLights: flow.get('alertLights') || [],",
        "    analysisCost: flow.get('analysisCost') || [],",
        "    analysisPeak: flow.get('analysisPeak') || [],",
        "    analysisTip: flow.get('analysisTip') || [],",
        "    analysisForecast: flow.get('analysisForecast') || [],",
        "    analysisRaw: flow.get('analysisRaw') || [],",
        "    analysisStatus: flow.get('analysisStatus') || [],",
        "    analysisDiagnostics: flow.get('analysisDiagnostics') || [],",
        "    cfgInUse: flow.get('cfgInUse') || [],",
        "    cfgStatus: flow.get('cfgStatus') || [],",
        "    startupInUse: flow.get('startupInUse') || [],",
        "    startupStatus: flow.get('startupStatus') || [],",
        "    kwhText: flow.get('kwhText') || [],",
        "    simTimeText: flow.get('simTimeText') || [],",
        "    alertConfig: cfg === undefined ? null : JSON.parse(JSON.stringify(cfg))",
        "};",
        "return msg;",
    ])

    reset_code = "\n".join([
        "flow.set('startupCaptured', true);",
        "for (const k of [",
        "    'gauge','chart','alertHousehold','alertAircon','alertLights',",
        "    'analysisCost','analysisPeak','analysisTip','analysisForecast',",
        "    'analysisRaw','analysisStatus','analysisDiagnostics',",
        "    'cfgInUse','cfgStatus','kwhText','simTimeText'",
        "]) { flow.set(k, []); }",
        "msg.statusCode = 200;",
        "msg.headers = { 'content-type': 'application/json; charset=utf-8' };",
        "msg.payload = { reset: true };",
        "return msg;",
    ])

    send_cfg_code = "\n".join([
        "const reply = { _msgid: msg._msgid, req: msg.req, res: msg.res, statusCode: 202, headers: {'content-type':'application/json'}, payload: { sent: true } };",
        "return [reply, { payload: msg.payload }];",
    ])

    trigger_poll_code = "\n".join([
        "const reply = { _msgid: msg._msgid, req: msg.req, res: msg.res, statusCode: 202, headers: {'content-type':'application/json'}, payload: { triggered: true } };",
        "return [reply, { payload: '' }];",
    ])

    trigger_kwh_code = "\n".join([
        "const reply = { _msgid: msg._msgid, req: msg.req, res: msg.res, statusCode: 202, headers: {'content-type':'application/json'}, payload: { triggered: true } };",
        "const sql = \"SELECT strftime('%d/%m/%Y %H:%M', MAX(timestamp), '+8 hours') AS time, SUM(energy_kwh) AS kwh FROM readings WHERE date(timestamp, '+8 hours') = (SELECT date(MAX(timestamp), '+8 hours') FROM readings)\";",
        "return [reply, { topic: sql }];",
    ])

    return [
        {"id": tab_id, "type": "tab", "label": "System Integration Observers", "disabled": False, "info": "Temporary test observers."},
        {"id": "sys_obs_gauge", "type": "function", "z": tab_id, "name": "Obs gauge", "func": _cap("gauge"), "outputs": 1, "noerr": 0, "libs": [], "x": 200, "y": 60, "wires": [[]]},
        {"id": "sys_obs_chart", "type": "function", "z": tab_id, "name": "Obs chart", "func": _cap("chart"), "outputs": 1, "noerr": 0, "libs": [], "x": 200, "y": 100, "wires": [[]]},
        {"id": "sys_obs_alert_h", "type": "function", "z": tab_id, "name": "Obs household alert", "func": _cap("alertHousehold"), "outputs": 1, "noerr": 0, "libs": [], "x": 200, "y": 140, "wires": [[]]},
        {"id": "sys_obs_alert_a", "type": "function", "z": tab_id, "name": "Obs aircon alert", "func": _cap("alertAircon"), "outputs": 1, "noerr": 0, "libs": [], "x": 200, "y": 180, "wires": [[]]},
        {"id": "sys_obs_alert_l", "type": "function", "z": tab_id, "name": "Obs lights alert", "func": _cap("alertLights"), "outputs": 1, "noerr": 0, "libs": [], "x": 200, "y": 220, "wires": [[]]},
        {"id": "sys_obs_anl_cost", "type": "function", "z": tab_id, "name": "Obs cost", "func": _cap("analysisCost"), "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 60, "wires": [[]]},
        {"id": "sys_obs_anl_peak", "type": "function", "z": tab_id, "name": "Obs peak", "func": _cap("analysisPeak"), "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 100, "wires": [[]]},
        {"id": "sys_obs_anl_tip", "type": "function", "z": tab_id, "name": "Obs tip", "func": _cap("analysisTip"), "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 140, "wires": [[]]},
        {"id": "sys_obs_anl_fc", "type": "function", "z": tab_id, "name": "Obs forecast", "func": _cap("analysisForecast"), "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 180, "wires": [[]]},
        {"id": "sys_obs_anl_raw", "type": "function", "z": tab_id, "name": "Obs analysis raw", "func": _cap("analysisRaw"), "outputs": 1, "noerr": 0, "libs": [], "x": 920, "y": 140, "wires": [[]]},
        {"id": "sys_obs_anl_status", "type": "function", "z": tab_id, "name": "Obs analysis status", "func": _cap("analysisStatus"), "outputs": 1, "noerr": 0, "libs": [], "x": 920, "y": 180, "wires": [[]]},
        {"id": "sys_obs_anl_diag", "type": "function", "z": tab_id, "name": "Obs analysis diag", "func": _cap("analysisDiagnostics"), "outputs": 1, "noerr": 0, "libs": [], "x": 920, "y": 220, "wires": [[]]},
        {"id": "sys_obs_cfg_inuse", "type": "function", "z": tab_id, "name": "Obs cfg in use", "func": startup_cfg_cap, "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 220, "wires": [[]]},
        {"id": "sys_obs_cfg_status", "type": "function", "z": tab_id, "name": "Obs cfg status", "func": startup_status_cap, "outputs": 1, "noerr": 0, "libs": [], "x": 440, "y": 260, "wires": [[]]},
        {"id": "sys_obs_kwh", "type": "function", "z": tab_id, "name": "Obs kWh", "func": _cap("kwhText"), "outputs": 1, "noerr": 0, "libs": [], "x": 680, "y": 60, "wires": [[]]},
        {"id": "sys_obs_simtime", "type": "function", "z": tab_id, "name": "Obs sim time", "func": _cap("simTimeText"), "outputs": 1, "noerr": 0, "libs": [], "x": 680, "y": 100, "wires": [[]]},
        {"id": "sys_test_get_in", "type": "http in", "z": tab_id, "name": "GET /__sys/events", "url": "/__sys/events", "method": "get", "upload": False, "skipBodyParsing": False, "x": 160, "y": 340, "wires": [["sys_test_get_fn"]]},
        {"id": "sys_test_get_fn", "type": "function", "z": tab_id, "name": "Return obs", "func": get_code, "outputs": 1, "noerr": 0, "libs": [], "x": 400, "y": 340, "wires": [["sys_test_http_res"]]},
        {"id": "sys_test_reset_in", "type": "http in", "z": tab_id, "name": "POST /__sys/reset", "url": "/__sys/reset", "method": "post", "upload": False, "skipBodyParsing": False, "x": 160, "y": 400, "wires": [["sys_test_reset_fn"]]},
        {"id": "sys_test_reset_fn", "type": "function", "z": tab_id, "name": "Reset obs", "func": reset_code, "outputs": 1, "noerr": 0, "libs": [], "x": 400, "y": 400, "wires": [["sys_test_http_res"]]},
        {"id": "sys_test_cfg_in", "type": "http in", "z": tab_id, "name": "POST /__sys/config", "url": "/__sys/config", "method": "post", "upload": False, "skipBodyParsing": False, "x": 160, "y": 460, "wires": [["sys_test_cfg_fn"]]},
        {"id": "sys_test_cfg_fn", "type": "function", "z": tab_id, "name": "Send via m4lo", "func": send_cfg_code, "outputs": 2, "noerr": 0, "libs": [], "x": 400, "y": 460, "wires": [["sys_test_http_res"], ["m4lo"]]},
        {"id": "sys_test_poll_in", "type": "http in", "z": tab_id, "name": "POST /__sys/poll", "url": "/__sys/poll", "method": "post", "upload": False, "skipBodyParsing": False, "x": 160, "y": 520, "wires": [["sys_test_poll_fn"]]},
        {"id": "sys_test_poll_fn", "type": "function", "z": tab_id, "name": "Trigger analysis poll", "func": trigger_poll_code, "outputs": 2, "noerr": 0, "libs": [], "x": 400, "y": 520, "wires": [["sys_test_http_res"], ["analysis_prepare"]]},
        {"id": "sys_test_kwh_in", "type": "http in", "z": tab_id, "name": "POST /__sys/kwh", "url": "/__sys/kwh", "method": "post", "upload": False, "skipBodyParsing": False, "x": 160, "y": 580, "wires": [["sys_test_kwh_fn"]]},
        {"id": "sys_test_kwh_fn", "type": "function", "z": tab_id, "name": "Trigger kWh query", "func": trigger_kwh_code, "outputs": 2, "noerr": 0, "libs": [], "x": 400, "y": 580, "wires": [["sys_test_http_res"], ["m4s3"]]},
        {"id": "sys_test_http_res", "type": "http response", "z": tab_id, "name": "Sys HTTP res", "statusCode": "", "headers": {"content-type": "application/json; charset=utf-8"}, "x": 680, "y": 460, "wires": []},
    ]


def _build_runtime_flows(
    db_path: Path, analysis_url: str, *, scheduled: bool = False
) -> list[dict[str, Any]]:
    """Create an isolated copy of the production flow with test-only observers."""
    flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
    by_id = {node["id"]: node for node in flows}
    database = by_id["7f9c240bb121e2a6"]
    if database["type"] != "sqlitedb":
        raise ValueError("Expected SQLite configuration node")
    database["db"] = str(db_path)

    prepare = by_id["analysis_prepare"]
    endpoint = "http://127.0.0.1:5000/analysis"
    if endpoint not in prepare["func"]:
        raise ValueError("Shared analysis endpoint changed")
    prepare["func"] = prepare["func"].replace(endpoint, analysis_url)

    if not scheduled:
        # Mock scenarios drive polls and kWh queries through test endpoints.
        for node_id in ("analysis_poll_inject", "m4i4"):
            by_id[node_id].update(once=False, repeat="")

    # Prevent manual sample injection from overwriting the real result.
    by_id["m4i8"]["d"] = True

    taps = {
        "5d02b22744214542": ("sys_obs_anl_raw",),
        "m4n3": ("sys_obs_anl_status",),
        "m4f9": ("sys_obs_gauge", "sys_obs_chart"),
        "m4f11": ("sys_obs_alert_h", "sys_obs_alert_a", "sys_obs_alert_l"),
        "m4f6": ("sys_obs_anl_cost", "sys_obs_anl_peak", "sys_obs_anl_tip", "sys_obs_anl_fc"),
        "m4f12": ("sys_obs_cfg_inuse", "sys_obs_cfg_status"),
        "m4f5": ("sys_obs_kwh", "sys_obs_simtime"),
    }
    for node_id, observers in taps.items():
        for index, observer in enumerate(observers):
            by_id[node_id]["wires"][index].append(observer)

    for node_id in ("analysis_handle_response", "analysis_handle_error"):
        diagnostic_wire = next(
            targets for targets in by_id[node_id]["wires"]
            if "analysis_diag_debug" in targets
        )
        diagnostic_wire.append("sys_obs_anl_diag")

    return flows + _build_integration_observer_tab()


class SharedSystemTestCase(unittest.TestCase):
    """Reusable isolated shared-flow runtime and dashboard observers."""

    temp_dir: Path
    db_path: Path
    port: int
    process: subprocess.Popen[str]
    log_path: Path

    @classmethod
    def _prepare_runtime(cls) -> None:
        if not SHARED_FLOWS_PATH.is_file():
            raise FileNotFoundError(f"Shared flows.json not found: {SHARED_FLOWS_PATH}")
        if not NODE_RED_ENTRY.is_file():
            raise FileNotFoundError(f"Node-RED entry not found: {NODE_RED_ENTRY}")

        directory = tempfile.TemporaryDirectory(prefix="system-integration-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.temp_dir = Path(directory.name)
        cls.db_path = cls.temp_dir / "readings.db"
        cls.port = _find_free_port()
        cls.log_path = cls.temp_dir / "nodered.log"

    @classmethod
    def _start_runtime(cls, analysis_url: str, *, scheduled: bool = False) -> None:
        """Start the real shared flow against a supplied local analysis service."""

        combined = _build_runtime_flows(cls.db_path, analysis_url, scheduled=scheduled)
        flows_file = cls.temp_dir / "flows.json"
        flows_file.write_text(json.dumps(combined, indent=2), encoding="utf-8")

        settings_js = (
            "module.exports = {\n"
            f"    uiPort: {cls.port},\n"
            '    uiHost: "127.0.0.1",\n'
            '    flowFile: "flows.json",\n'
            '    credentialSecret: "system-integration-test-secret",\n'
            "    editorTheme: { tours: false },\n"
            '    logging: { console: { level: "info", metrics: false, audit: false } }\n'
            "};\n"
        )
        (cls.temp_dir / "settings.js").write_text(settings_js, encoding="utf-8")

        cls._log_handle = cls.log_path.open("w", encoding="utf-8")
        cls.addClassCleanup(cls._stop_runtime)
        env = os.environ.copy()
        env["NODE_RED_ENABLE_PROJECTS"] = "false"

        cls.process = subprocess.Popen(
            ["node", str(NODE_RED_ENTRY), "--userDir", str(cls.temp_dir), str(flows_file)],
            cwd=str(NODE_RED_DIR),
            stdout=cls._log_handle,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        cls._wait_ready(timeout_s=35.0)
        cls._wait_startup_init(timeout_s=5.0)

    @classmethod
    def _stop_runtime(cls) -> None:
        if getattr(cls, "process", None) is not None and cls.process.poll() is None:
            cls.process.terminate()
            try:
                cls.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                cls.process.kill()
                cls.process.wait(timeout=5)
        if getattr(cls, "_log_handle", None) is not None:
            cls._log_handle.close()

    @classmethod
    def _http(
        cls,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=20)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, raw
        finally:
            conn.close()

    @classmethod
    def _wait_ready(cls, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                logs = cls.log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Node-RED exited early ({cls.process.returncode}):\n{logs}")
            try:
                status, _ = cls._http("GET", "/__sys/events")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.15)
        logs = cls.log_path.read_text(encoding="utf-8", errors="replace")
        raise TimeoutError(f"Node-RED did not become ready within {timeout_s}s:\n{logs}")

    @classmethod
    def _wait_startup_init(cls, timeout_s: float) -> None:
        """Wait for startup SQLite CREATE TABLE (m4i1) and initial config publication (config_startup_inject)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            table_ok = False
            if cls.db_path.is_file():
                try:
                    with contextlib.closing(sqlite3.connect(cls.db_path)) as conn:
                        row = conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name='readings'"
                        ).fetchone()
                        table_ok = row is not None
                except sqlite3.Error:
                    pass
            status, body = cls._http("GET", "/__sys/events")
            cfg_ok = status == 200 and len(json.loads(body).get("startupInUse", [])) >= 1
            if table_ok and cfg_ok:
                return
            time.sleep(0.05)

        raise TimeoutError("SQLite table or startup configuration did not initialize")

    def _events(self) -> dict[str, Any]:
        status, body = self._http("GET", "/__sys/events")
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def _db_count(self) -> int:
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM readings").fetchone()[0])

    def _wait_db_count(self, expected: int, timeout_s: float = 10.0) -> int:
        deadline = time.monotonic() + timeout_s
        last = -1
        while time.monotonic() < deadline:
            last = self._db_count()
            if last == expected:
                return last
            time.sleep(0.04)
        return last

    def _post_live(
        self,
        timestamp: str,
        *,
        fridge: float = 0,
        aircon: float = 0,
        lights: float = 0,
        washing_machine: float = 0,
        kettle: float = 0,
        energy_overrides: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        before_gauge = len(self._events()["gauge"])
        batch = _live_batch(
            timestamp,
            fridge=fridge,
            aircon=aircon,
            lights=lights,
            washing_machine=washing_machine,
            kettle=kettle,
            energy_overrides=energy_overrides,
        )
        status, body = self._http(
            "POST",
            "/readings?mode=live",
            body=json.dumps(batch).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, f"POST /readings?mode=live failed: {status} {body}")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            ev = self._events()
            if len(ev["gauge"]) > before_gauge:
                time.sleep(0.06)
                return self._events()
            time.sleep(0.02)
        self.fail(f"Gauge event did not arrive for {timestamp}")
        return {}

    def _send_config(self, payload: Any) -> dict[str, Any]:
        before = len(self._events()["cfgStatus"])
        status, body = self._http(
            "POST",
            "/__sys/config",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 202, body)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ev = self._events()
            if len(ev["cfgStatus"]) > before:
                time.sleep(0.06)
                return self._events()
            time.sleep(0.02)
        self.fail("Timed out waiting for configuration status update")
        return {}

    def _trigger_analysis_poll(self) -> dict[str, Any]:
        before = len(self._events()["analysisCost"])
        status, body = self._http("POST", "/__sys/poll", body=b"{}", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 202, body)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            ev = self._events()
            if len(ev["analysisCost"]) > before:
                time.sleep(0.06)
                return self._events()
            time.sleep(0.02)
        self.fail("Timed out waiting for analysis formatter output")
        return {}

    @staticmethod
    def _load_simulator_api() -> tuple[Any, Any, Any, Any, str]:
        """Import real simulator modules deterministically without relying on prior test order."""
        sim_str = str(SIMULATOR_DIR)
        if sim_str not in sys.path:
            sys.path.insert(0, sim_str)
        from appliances import MALAYSIA_TIME  # type: ignore[import-not-found]
        from household import default_household  # type: ignore[import-not-found]
        from sender import LIVE, NodeRedSender  # type: ignore[import-not-found]
        from simulation import Simulation  # type: ignore[import-not-found]

        return MALAYSIA_TIME, default_household, NodeRedSender, Simulation, LIVE


class SystemIntegrationTests(SharedSystemTestCase):
    """End-to-end integration tests (I01-I35) with the mock analysis API."""

    mock_analysis: _LocalMockAnalysisServer

    @classmethod
    def setUpClass(cls) -> None:
        cls._prepare_runtime()
        cls.mock_analysis = _LocalMockAnalysisServer()
        cls.mock_analysis.start()
        cls.addClassCleanup(cls.mock_analysis.stop)
        cls._start_runtime(f"http://127.0.0.1:{cls.mock_analysis.port}/analysis")

    def setUp(self) -> None:
        self.mock_analysis.start()
        self.mock_analysis.reset()

        # Clear SQLite readings table cleanly (preserving table & schema created by m4i1).
        if self.db_path.is_file():
            with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
                conn.execute("DELETE FROM readings")
                conn.commit()

        # Reset alert & polling runtime contexts via Admin API.
        for ctx in (
            "/context/node/household_alert_evaluate/householdAlertState",
            "/context/node/duration_evaluate/prolongedUsageState",
            "/context/flow/tab_analysis_polling/analysisPollState",
        ):
            status, _ = self._http("DELETE", ctx)
            self.assertIn(status, (200, 204, 404))

        # Restore default alertConfig via Configuration out (m4lo) for non-startup tests.
        if self._testMethodName != "test_i22_startup_configuration_published":
            default_cfg = json.dumps({
                "powerThresholdW": 2000,
                "airconDurationMin": 240,
                "lightsDurationMin": 180,
            }).encode("utf-8")
            self._http("POST", "/__sys/config", body=default_cfg, headers={"Content-Type": "application/json"})
            time.sleep(0.06)

        status, _ = self._http("POST", "/__sys/reset", body=b"{}", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)

    # ------------------------------------------------------------------
    # Structural & Startup Integrity (I01 - I06, I34 - I35)
    # ------------------------------------------------------------------

    def test_i01_all_integrated_flow_tabs_load(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        labels = {n["label"] for n in flows if n.get("type") == "tab"}
        expected = {
            "Energy readings",
            "Test data",
            "Data Ingestion",
            "Data Routing",
            "Household Power Aggregation",
            "Household Power Alerts",
            "Prolonged Usage Monitoring",
            "Alert Configuration",
            "Analysis API Polling",
        }
        self.assertEqual(labels, expected)

    def test_i02_all_node_ids_unique(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        ids = [n["id"] for n in flows]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate node IDs found in shared flows.json")

    def test_i03_all_internal_node_references_resolve(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        by_id = {n["id"]: n for n in flows}
        tab_ids = {n["id"] for n in flows if n.get("type") == "tab"}
        for n in flows:
            if n.get("z"):
                self.assertIn(n["z"], tab_ids, f"Invalid z on {n['id']}")
            for branch in n.get("wires") or []:
                for target in branch:
                    self.assertIn(target, by_id, f"Broken wire {n['id']} -> {target}")
            for target in n.get("links") or []:
                self.assertIn(target, by_id, f"Broken link {n['id']} -> {target}")
                self.assertIn(n["id"], by_id[target].get("links") or [], f"Asymmetric link {n['id']} <-> {target}")
            for target in n.get("scope") or []:
                self.assertIn(target, by_id, f"Broken scope {n['id']} -> {target}")
            for ref_key in ("mydb", "group", "page", "ui", "theme"):
                if n.get(ref_key):
                    self.assertIn(n[ref_key], by_id, f"Broken {ref_key} on {n['id']}")

    def test_i04_exactly_one_post_readings_handler_exists(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        ids = {n["id"] for n in flows}
        for retired in ("a3a3109b6ca0def8", "m4f1", "c820534bbd4707f7", "m4f3", "m4f4", "m4d1"):
            self.assertNotIn(retired, ids, f"Legacy node {retired} must be retired")
        handlers = [
            n for n in flows
            if n.get("type") == "http in"
            and n.get("url") == "/readings"
            and str(n.get("method", "")).lower() == "post"
            and not n.get("d")
        ]
        self.assertEqual(len(handlers), 1)
        self.assertEqual(handlers[0]["id"], "ingestion_http_in")

    def test_i05_automatic_fake_reading_generation_disabled(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        fake_inject = next((n for n in flows if n.get("id") == "m4i7"), None)
        self.assertIsNotNone(fake_inject)
        self.assertTrue(fake_inject.get("d"), "m4i7 (Every 2 s) must remain disabled")

    def test_i06_all_eight_agreed_link_connections_exist(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        by_id = {n["id"]: n for n in flows}
        expected_pairs = [
            ("routing_storage_out", "m4n1"),
            ("aggregation_live_readings_out", "m4n2"),
            ("household_alert_alerts_out", "451bccda07160538"),
            ("duration_alerts_out", "451bccda07160538"),
            ("analysis_out", "5d02b22744214542"),
            ("analysis_status_out", "m4n3"),
            ("config_status_out", "m4n4"),
            ("m4lo", "config_in"),
        ]
        for out_id, in_id in expected_pairs:
            self.assertIn(in_id, by_id[out_id].get("links") or [], f"Missing link {out_id} -> {in_id}")
            self.assertIn(out_id, by_id[in_id].get("links") or [], f"Missing reverse link {in_id} <- {out_id}")
        # Verify visible feature-based Link node names (no M4 prefix).
        for nid, expected_name in (
            ("m4n1", "Storage in"),
            ("m4n2", "Live readings in"),
            ("m4n3", "Analysis status in"),
            ("m4n4", "Configuration status in"),
            ("m4lo", "Configuration out"),
        ):
            self.assertEqual(by_id[nid].get("name"), expected_name)

    # ------------------------------------------------------------------
    # SQLite Persistence & Schema Verification (I07 - I11)
    # ------------------------------------------------------------------

    def test_i07_valid_live_readings_persist_to_sqlite(self) -> None:
        self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300, lights=80, kettle=2200)
        self.assertEqual(self._wait_db_count(5), 5)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            cols = conn.execute("PRAGMA table_info(readings)").fetchall()
            col_names = [c[1] for c in cols]
            pk_cols = [c[1] for c in sorted((c for c in cols if c[5] > 0), key=lambda c: c[5])]
            self.assertEqual(col_names, ["appliance", "timestamp", "watts", "energy_kwh"])
            self.assertEqual(pk_cols, ["timestamp", "appliance"])

    def test_i08_historical_readings_persist_without_live_events(self) -> None:
        hist = _live_batch("2026-12-20T08:00:00Z", fridge=150, aircon=1300, lights=80, kettle=2200)
        status, body = self._http(
            "POST",
            "/readings?mode=historical",
            body=json.dumps(hist).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(self._wait_db_count(5), 5)
        time.sleep(0.1)
        ev = self._events()
        self.assertEqual(len(ev["gauge"]), 0)
        self.assertEqual(len(ev["chart"]), 0)
        self.assertEqual(len(ev["alertHousehold"]), 0)

    def test_i09_invalid_batch_produces_no_database_writes(self) -> None:
        bad = _live_batch("2026-12-22T12:02:00Z", fridge=150)
        bad[0]["watts"] = -10
        status, _ = self._http(
            "POST",
            "/readings?mode=live",
            body=json.dumps(bad).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        time.sleep(0.15)
        self.assertEqual(self._db_count(), 0)

    def test_i10_duplicate_batch_preserves_database_row_count(self) -> None:
        self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300)
        self.assertEqual(self._wait_db_count(5), 5)
        self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300)
        time.sleep(0.15)
        self.assertEqual(self._db_count(), 5)

    def test_i11_interval_energy_stored_accurately(self) -> None:
        # Include 0 W with positive interval energy_kwh (switched off mid-interval).
        self._post_live(
            "2026-12-22T12:06:00Z",
            fridge=150,
            aircon=0,
            lights=80,
            energy_overrides={"fridge": 0.005, "aircon": 0.02, "lights": 0.003, "washing_machine": 0, "kettle": 0},
        )
        self.assertEqual(self._wait_db_count(5), 5)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT watts, energy_kwh FROM readings WHERE appliance='aircon' AND timestamp='2026-12-22T12:06:00Z'"
            ).fetchone()
            self.assertEqual(row, (0.0, 0.02))

    # ------------------------------------------------------------------
    # Dashboard Live Widgets & Alerts (I12 - I18)
    # ------------------------------------------------------------------

    def test_i12_total_household_power_reaches_gauge_input(self) -> None:
        ev = self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300, lights=80, kettle=2200)
        self.assertEqual(len(ev["gauge"]), 1)
        self.assertEqual(ev["gauge"][0]["payload"], 3730)

    def test_i13_five_appliance_readings_reach_chart_input(self) -> None:
        ev = self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1300, lights=80, washing_machine=0, kettle=2200)
        self.assertEqual(len(ev["chart"]), 5)
        by_app = {item["topic"]: item["payload"] for item in ev["chart"]}
        self.assertEqual(by_app, {"fridge": 150, "aircon": 1300, "lights": 80, "washing_machine": 0, "kettle": 2200})

    def test_i14_household_warnings_reach_correct_display(self) -> None:
        ev = self._post_live("2026-12-22T12:02:00Z", fridge=150, lights=80, kettle=2200)  # 2430 W
        self.assertEqual(len(ev["alertHousehold"]), 1)
        self.assertIn("2430 W", ev["alertHousehold"][0]["payload"])
        self.assertEqual(len(ev["alertAircon"]), 0)
        self.assertEqual(len(ev["alertLights"]), 0)

    def test_i15_household_recovery_reaches_correct_display(self) -> None:
        self._post_live("2026-12-22T12:02:00Z", fridge=150, lights=80, kettle=2200)  # 2430 W -> active
        ev = self._post_live("2026-12-22T12:04:00Z", fridge=150, lights=80)  # 230 W -> recovered
        self.assertEqual(len(ev["alertHousehold"]), 2)
        self.assertIn("normal", ev["alertHousehold"][1]["payload"].lower())

    def test_i16_aircon_duration_warnings_reach_correct_display(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=700)
        ev = self._post_live("2026-12-22T14:00:00Z", aircon=700)  # 240 min
        self.assertEqual(len(ev["alertAircon"]), 1)
        self.assertIn("Air conditioner", ev["alertAircon"][0]["payload"])
        self.assertEqual(len(ev["alertLights"]), 0)

    def test_i17_lights_duration_warnings_reach_correct_display(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", lights=80)
        ev = self._post_live("2026-12-22T13:00:00Z", lights=80)  # 180 min
        self.assertEqual(len(ev["alertLights"]), 1)
        self.assertIn("Lights", ev["alertLights"][0]["payload"])
        self.assertEqual(len(ev["alertAircon"]), 0)

    def test_i18_simultaneous_alerts_remain_independent(self) -> None:
        self._post_live("2026-12-22T10:00:00Z", aircon=700, lights=80)
        # 4 hours later + kettle ON (total 3130 W > 2000 W): all three rules fire cleanly into separate displays!
        ev = self._post_live("2026-12-22T14:00:00Z", fridge=150, aircon=700, lights=80, kettle=2200)
        self.assertEqual(len(ev["alertHousehold"]), 1)
        self.assertEqual(len(ev["alertAircon"]), 1)
        self.assertEqual(len(ev["alertLights"]), 1)

    # ------------------------------------------------------------------
    # Dashboard Configuration Round-Trip (I19 - I22, I33)
    # ------------------------------------------------------------------

    def test_i19_configuration_updates_reach_configuration_manager(self) -> None:
        ev = self._send_config({"powerThresholdW": 2500, "airconDurationMin": 180, "lightsDurationMin": 120})
        self.assertEqual(ev["cfgInUse"][-1]["payload"], "2500 W, aircon 180 min, lights 120 min")
        self.assertEqual(ev["cfgStatus"][-1]["payload"], "OK")

    def test_i20_valid_configuration_changes_affect_live_monitoring(self) -> None:
        self._post_live("2026-12-22T12:00:00Z", fridge=150, aircon=1750)  # 1900 W under 2000 W -> no alert
        self.assertEqual(len(self._events()["alertHousehold"]), 0)
        self._send_config({"powerThresholdW": 1800, "airconDurationMin": 240, "lightsDurationMin": 180})
        ev = self._post_live("2026-12-22T12:02:00Z", fridge=150, aircon=1750)  # 1900 W > 1800 W -> active
        self.assertEqual(len(ev["alertHousehold"]), 1)
        self.assertIn("1800 W", ev["alertHousehold"][0]["payload"])

    def test_i21_invalid_changes_preserve_previous_settings(self) -> None:
        self._send_config({"powerThresholdW": 1800, "airconDurationMin": 240, "lightsDurationMin": 180})
        ev = self._send_config({"powerThresholdW": -500, "airconDurationMin": 240, "lightsDurationMin": 180})
        self.assertEqual(ev["cfgInUse"][-1]["payload"], "1800 W, aircon 240 min, lights 180 min")
        self.assertTrue(ev["cfgStatus"][-1]["payload"].startswith("Not saved:"))
        self.assertEqual(ev["alertConfig"]["powerThresholdW"], 1800)

    def test_i22_startup_configuration_published(self) -> None:
        ev = self._events()
        self.assertGreaterEqual(len(ev["startupInUse"]), 1)
        self.assertEqual(ev["startupInUse"][0]["payload"], "2000 W, aircon 240 min, lights 180 min")
        self.assertEqual(ev["startupStatus"][0]["payload"], "OK")

    def test_i33_dashboard_input_changes_do_not_create_configuration_loops(self) -> None:
        ev = self._send_config({"powerThresholdW": 2100, "airconDurationMin": 200, "lightsDurationMin": 150})
        time.sleep(0.15)
        ev2 = self._events()
        self.assertEqual(len(ev["cfgStatus"]), 1)
        self.assertEqual(len(ev2["cfgStatus"]), 1)

    # ------------------------------------------------------------------
    # Analysis Formatting, Availability & Recovery (I23 - I27, I32)
    # ------------------------------------------------------------------

    def test_i23_analysis_results_reach_dashboard_formatter(self) -> None:
        self.mock_analysis.configure(status=200, json_body=VALID_ANALYSIS)
        ev = self._trigger_analysis_poll()
        self.assertEqual(ev["analysisCost"][-1]["payload"], "RM 8.75")
        self.assertEqual(ev["analysisPeak"][-1]["payload"], "22:00")
        self.assertEqual(ev["analysisTip"][-1]["payload"], VALID_ANALYSIS["tip"])
        self.assertEqual(ev["analysisForecast"][-1]["payload"], "120.00")

    def test_i24_valid_zero_cost_distinguishable_from_failure(self) -> None:
        self.mock_analysis.configure(status=200, json_body=EMPTY_DATASET_ANALYSIS)
        ev_ok = self._trigger_analysis_poll()
        self.assertEqual(ev_ok["analysisCost"][-1]["payload"], "RM 0.00")

        self.mock_analysis.configure(status=503, json_body={"error": "db unavailable"})
        ev_down = self._trigger_analysis_poll()
        self.assertEqual(ev_down["analysisCost"][-1]["payload"], "Unavailable")

    def test_i25_null_forecast_presented_as_na(self) -> None:
        self.mock_analysis.configure(status=200, json_body=EMPTY_DATASET_ANALYSIS)
        ev = self._trigger_analysis_poll()
        self.assertEqual(ev["analysisForecast"][-1]["payload"], "N/A")
        self.assertEqual(ev["analysisPeak"][-1]["payload"], "N/A")

    def test_i26_service_failure_displays_unavailable(self) -> None:
        self.mock_analysis.stop()
        try:
            ev = self._trigger_analysis_poll()
            self.assertEqual(ev["analysisCost"][-1]["payload"], "Unavailable")
            self.assertEqual(ev["analysisPeak"][-1]["payload"], "Unavailable")
            self.assertEqual(ev["analysisTip"][-1]["payload"], "Unavailable")
            self.assertEqual(ev["analysisForecast"][-1]["payload"], "Unavailable")
        finally:
            self.mock_analysis.start()

    def test_i27_service_recovery_restores_analysis(self) -> None:
        self.mock_analysis.stop()
        ev_down = self._trigger_analysis_poll()
        self.assertEqual(ev_down["analysisCost"][-1]["payload"], "Unavailable")

        self.mock_analysis.start()
        self.mock_analysis.configure(status=200, json_body=VALID_ANALYSIS)
        ev_up = self._trigger_analysis_poll()
        self.assertEqual(ev_up["analysisCost"][-1]["payload"], "RM 8.75")
        self.assertEqual(ev_up["analysisForecast"][-1]["payload"], "120.00")

    def test_i32_live_monitoring_continues_during_analysis_failure(self) -> None:
        self.mock_analysis.stop()
        try:
            ev_down = self._trigger_analysis_poll()
            self.assertEqual(ev_down["analysisCost"][-1]["payload"], "Unavailable")
            ev_live = self._post_live("2026-12-22T12:02:00Z", fridge=150, lights=80, kettle=2200)  # 2430 W
            self.assertEqual(self._wait_db_count(5), 5)
            self.assertEqual(ev_live["gauge"][-1]["payload"], 2430)
            self.assertEqual(len(ev_live["alertHousehold"]), 1)
        finally:
            self.mock_analysis.start()

    # ------------------------------------------------------------------
    # Real Simulator Preload, Live Batch, Replay & Midnight (I28 - I31)
    # ------------------------------------------------------------------

    def _run_simulator_preload_and_first_live(self) -> tuple[Any, list[Any], str]:
        """Execute the real simulator classes directly against the isolated Node-RED endpoint."""
        malaysia_time, default_household, node_red_sender_cls, simulation_cls, live_mode = (
            self._load_simulator_api()
        )

        url = f"http://127.0.0.1:{self.port}/readings"
        sender = node_red_sender_cls(url=url, timeout_seconds=10)
        household = default_household(seed=0)
        live_start = datetime(2026, 12, 25, 17, 30, tzinfo=malaysia_time)
        sim = simulation_cls(household, sender, live_start, past_days=30)
        ok = sim.send_past_data()
        self.assertTrue(ok, "Simulator send_past_data() did not deliver all historical batches")
        self.assertEqual(sender.rejected_count, 0)
        first_live_time = live_start + simulation_cls.LIVE_STEP
        first_live_readings = household.read_all(first_live_time)
        return sender, first_live_readings, live_mode

    def test_i28_historical_preload_reaches_14755_rows(self) -> None:
        self._run_simulator_preload_and_first_live()
        self.assertEqual(self._wait_db_count(14755, timeout_s=15.0), 14755)
        time.sleep(0.1)
        ev = self._events()
        self.assertEqual(len(ev["gauge"]), 0, "Historical preload must not update live gauge")
        self.assertEqual(len(ev["alertHousehold"]), 0, "Historical preload must not fire live alerts")

    def test_i29_first_live_batch_reaches_14760_rows(self) -> None:
        sender, first_live, live_mode = self._run_simulator_preload_and_first_live()
        self.assertEqual(self._wait_db_count(14755, timeout_s=15.0), 14755)
        self.assertTrue(sender.send(first_live, live_mode))
        self.assertEqual(self._wait_db_count(14760, timeout_s=10.0), 14760)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(self._events()["gauge"]) < 1:
            time.sleep(0.03)
        self.assertEqual(len(self._events()["gauge"]), 1)

    def test_i30_replay_preserves_14760_rows(self) -> None:
        sender, first_live, live_mode = self._run_simulator_preload_and_first_live()
        self.assertEqual(self._wait_db_count(14755, timeout_s=15.0), 14755)
        self.assertTrue(sender.send(first_live, live_mode))
        self.assertEqual(self._wait_db_count(14760, timeout_s=10.0), 14760)
        # Replay exact same first live batch.
        self.assertTrue(sender.send(first_live, live_mode))
        time.sleep(0.2)
        self.assertEqual(self._db_count(), 14760)

    def test_i31_simulated_midnight_changes_daily_totals_correctly(self) -> None:
        # 2026-12-25 23:58 MYT == 2026-12-25T15:58:00Z (day 1: 0.500 kWh total).
        self._post_live(
            "2026-12-25T15:58:00Z",
            aircon=1200,
            energy_overrides={"fridge": 0.1, "aircon": 0.4, "lights": 0, "washing_machine": 0, "kettle": 0},
        )
        self.assertEqual(self._wait_db_count(5), 5)

        self._http("POST", "/__sys/kwh", body=b"{}", headers={"Content-Type": "application/json"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(self._events()["kwhText"]) < 1:
            time.sleep(0.02)
        self.assertEqual(self._events()["kwhText"][-1]["payload"], "0.500 kWh")

        # 2026-12-26 00:00 MYT == 2026-12-25T16:00:00Z (new MYT day: 0.050 kWh only!).
        self._post_live(
            "2026-12-25T16:00:00Z",
            fridge=150,
            energy_overrides={"fridge": 0.05, "aircon": 0, "lights": 0, "washing_machine": 0, "kettle": 0},
        )
        self.assertEqual(self._wait_db_count(10), 10)

        self._http("POST", "/__sys/kwh", body=b"{}", headers={"Content-Type": "application/json"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(self._events()["kwhText"]) < 2:
            time.sleep(0.02)
        self.assertEqual(self._events()["kwhText"][-1]["payload"], "0.050 kWh")

    # ------------------------------------------------------------------
    # Dashboard Accessibility & Clean Runtime Startup (I34 - I35)
    # ------------------------------------------------------------------

    def test_i34_existing_dashboard_widgets_remain_available(self) -> None:
        flows = json.loads(SHARED_FLOWS_PATH.read_text(encoding="utf-8"))
        ids = {n["id"] for n in flows}
        for widget_id in (
            "m4ga", "m4ch", "m4t1", "m4t2", "m4t3", "m4t4",
            "f0fdcd5fded31569", "c918015fc9c7df71",
            "m4t6", "m4t7", "m4t8", "m4t9", "m4t10", "m4fm",
        ):
            self.assertIn(widget_id, ids, f"Expected dashboard widget {widget_id} missing")

        status_dash, body_dash = self._http("GET", "/dashboard/energy")
        self.assertEqual(status_dash, 200, f"GET /dashboard/energy returned {status_dash}")
        self.assertIn("html", body_dash.lower())

    def test_i35_integrated_runtime_starts_without_missing_node_types(self) -> None:
        status_editor, _ = self._http("GET", "/")
        self.assertEqual(status_editor, 200)
        logs = self.log_path.read_text(encoding="utf-8", errors="replace")
        self.assertNotIn("Waiting for missing types", logs)
        self.assertNotIn("missing-types", logs)
        self.assertIn("Started flows", logs)


if __name__ == "__main__":
    unittest.main()
