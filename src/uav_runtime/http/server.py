"""Local development HTTP server for the Runtime HTTP Bridge.

Run with:
    python -m uav_runtime.http.server

This server intentionally uses only stdlib HTTP primitives.  It exposes a fixed
/api allowlist for the local swarm-console frontend and never runs arbitrary
commands supplied by the browser.
"""
from __future__ import annotations

import json
import os
import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from uav_runtime.http.local_model_preview import LocalPreviewModel, PREVIEW_PATH
from uav_runtime.http.model_preview_config import ModelPreviewConfig
from uav_runtime.http.routes import configure_demo, dispatch
from uav_runtime.http.sitl_proposal import PREVIEW_PATH as SITL_PREVIEW_PATH

ALLOWED_ORIGINS = {
    "http://localhost:5178",
    "http://127.0.0.1:5178",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    # 三维视图自身的来源。它在 5179 由 Vite 提供，并且是 5178 主控制台的
    # iframe 子页面；嵌入时它与父页面不同源，因此从这里发出的飞行动作请求
    # 属于跨域，必须在白名单里才不会被浏览器拦掉。
    # 5179 与 5178 同样只监听 127.0.0.1，无对外暴露。
    "http://localhost:5179",
    "http://127.0.0.1:5179",
}

_PREVIEW_READ_PATHS = frozenset({
    "/api/health", "/api/replay", "/api/capabilities", "/api/events",
    "/api/actions/recent", "/api/actions/lifecycle", "/api/policy/decisions",
    "/api/skills", "/api/telemetry/latest", "/api/vehicles", "/api/snapshot",
    "/api/vehicle-snapshot", "/api/agent/status", "/api/simulation/status",
    "/api/simulation/runtime-telemetry", "/api/mission/progress",
})
_CONSOLE_ORIGINS = frozenset(origin for origin in ALLOWED_ORIGINS if not origin.endswith(":5179"))


class RuntimeHttpBridgeHandler(BaseHTTPRequestHandler):
    """HTTP bridge handler for local frontend development.

    CORS is restricted to local Vite development origins.  This is not a public
    service and should not be deployed on an untrusted network without adding
    authentication, authorization, TLS, and explicit operational controls.
    """

    server_version = "UavRuntimeHttpBridge/0.1"
    local_preview_model: LocalPreviewModel | None = None
    local_model_preview_only = False

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib handler API
        self._send_json(204, {})

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        self._handle_json_request()

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        self._handle_json_request()

    def _handle_json_request(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        preview_model = getattr(self, "local_preview_model", None)
        preview_only = getattr(self, "local_model_preview_only", False)
        model_request = preview_model is not None and self.command == "POST" and path == PREVIEW_PATH
        from uav_runtime.http import routes
        sitl_request = (self.command == "POST" and (path == SITL_PREVIEW_PATH
                        or (routes.SITL_MISSION is not None and path in {"/api/plans/execute", "/api/actions/land"})))
        try:
            if (preview_only or model_request) and not self._allow_local_preview_request(path):
                return
            if sitl_request and not self._allow_sitl_request():
                return
            demo_post = self.command == "POST" and path.startswith("/api/demo/")
            platform_post = self.command == "POST" and (path.startswith("/api/platform/") or path in {
                "/api/simulation/evidence", "/api/coordinates/calibration",
            })
            if demo_post or platform_post:
                origin = self.headers.get("Origin")
                if ((demo_post and self.client_address[0] != "127.0.0.1")
                        or (origin is not None and origin not in ALLOWED_ORIGINS)):
                    error = "local_demo_origin_required" if demo_post else "origin_not_allowed"
                    self._send_json(403, {"error": error})
                    return
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    self._send_json(415, {"error": "json_content_type_required"})
                    return
            if demo_post:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                if not 1 <= length <= 4096:
                    self._send_json(400, {"error": "invalid_demo_body_length"})
                    return
            if self.command == "GET" and parsed.path == "/api/platform/events/stream":
                from uav_runtime.http import routes
                if routes.PLATFORM_GATEWAY is not None:
                    routes.PLATFORM_GATEWAY.stream_to(self, self.path)
                    return
            body = self._read_json_body() if self.command == "POST" else {}
            if model_request and body.get("dry_run", True) is not True:
                self._send_json(400, {"error": "preview_dry_run_required", "execution_authorized": False})
                return
            status, payload = dispatch(
                self.command, parsed.path, body=body, query=parsed.query, preview_model=preview_model,
            )
            self._send_json(status, payload)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid_json",
                                  **({"execution_authorized": False} if sitl_request else {})})
        except Exception as exc:  # keep local bridge failures visible as JSON
            self._send_json(500, {"error": "internal_error", "detail": type(exc).__name__,
                                  **({"execution_authorized": False} if sitl_request else {})})

    def _allow_sitl_request(self) -> bool:
        port = self.server.server_port
        origin = self.headers.get_all("Origin", [])
        host = self.headers.get_all("Host", [])
        if (self.client_address[0] != "127.0.0.1" or host not in ([f"127.0.0.1:{port}"], [f"localhost:{port}"])
                or (origin and (len(origin) != 1 or origin[0] not in _CONSOLE_ORIGINS))):
            self._send_json(403, {"error": "local_sitl_console_required", "execution_authorized": False})
            return False
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "json_content_type_required", "execution_authorized": False})
            return False
        lengths = self.headers.get_all("Content-Length", [])
        if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                or len(lengths[0]) > 4 or not 1 <= int(lengths[0]) <= 4096):
            self._send_json(400, {"error": "invalid_sitl_body_length", "execution_authorized": False})
            return False
        return True

    def _allow_local_preview_request(self, path: str) -> bool:
        port = self.server.server_port
        origin = self.headers.get_all("Origin", [])
        host = self.headers.get_all("Host", [])
        allowed_host = host in ([f"127.0.0.1:{port}"], [f"localhost:{port}"])
        allowed_origin = not origin or (len(origin) == 1 and origin[0] in ALLOWED_ORIGINS)
        if self.client_address[0] != "127.0.0.1" or not allowed_host or not allowed_origin:
            self._send_json(403, {"error": "local_model_preview_loopback_required"})
            return False
        if self.command == "GET" and path in _PREVIEW_READ_PATHS:
            return True
        if self.command != "POST" or path != PREVIEW_PATH:
            self._send_json(403, {"error": "local_model_preview_only", "execution_authorized": False})
            return False
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "json_content_type_required"})
            return False
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 4:
            self._send_json(400, {"error": "invalid_preview_body_length"})
            return False
        if not 1 <= int(lengths[0]) <= 4096:
            self._send_json(400, {"error": "invalid_preview_body_length"})
            return False
        return True

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise json.JSONDecodeError("expected object", raw, 0)
        return data

    def _send_json(self, status: int, payload: Any) -> None:
        body = b"" if status == 204 else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # A browser closing/refreshing aborts header writes as well as body
        # writes. Handle disconnects here, including 400/500 and OPTIONS, so
        # no second response is attempted on a closed socket.
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_cors_headers()
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def log_message(self, fmt: str, *args: object) -> None:
        # Keep test output and local console readable; operators can add structured
        # access logging later if this bridge grows beyond local development.
        return


def create_server(
    host: str = "127.0.0.1", port: int = 8765, *, preview_model: LocalPreviewModel | None = None,
    preview_only: bool = False,
) -> ThreadingHTTPServer:
    if preview_model is None and not preview_only:
        return ThreadingHTTPServer((host, port), RuntimeHttpBridgeHandler)
    if host != "127.0.0.1":
        raise ValueError("local model preview must bind IPv4 loopback")

    class PreviewHandler(RuntimeHttpBridgeHandler):
        local_preview_model = preview_model
        local_model_preview_only = preview_only

    return ThreadingHTTPServer((host, port), PreviewHandler)


def main(argv=None) -> int:
    from uav_runtime.http import routes
    from uav_runtime.http.state_store import RuntimeStateStore
    from uav_runtime.http.sitl_mission import SitlMission
    from uav_runtime.runtime.vehicle_registry import VehicleRegistry
    from uav_runtime.platform.deployment import select_registry
    from uav_runtime.platform.gateway import PlatformGateway
    from uav_runtime.platform.ownership import TransportLease
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exclude-node", action="append", default=[])
    parser.add_argument("--vehicle-config")
    parser.add_argument("--platform-url")
    parser.add_argument("--platform-token-file", type=Path)
    parser.add_argument("--run-id", help="Active Simulation harness identity for read-only health evidence")
    parser.add_argument("--sitl-planner-url", help="Opt-in local algorithm proposal provider (IPv4 loopback)")
    parser.add_argument("--sitl-safety-file", type=Path, help="Simulation-owned route approval for isolated SITL")
    parser.add_argument("--sitl-single-vehicle-trial", choices=("UAV-01",),
                        help="Review only the approved first sortie, with all three SITL nodes present")
    parser.add_argument("--read-only-model-preview", action="store_true",
                        help="Stand-alone preview diagnostics; disables telemetry and other writes")
    args = parser.parse_args(argv)
    if args.read_only_model_preview and (args.platform_url or args.platform_token_file):
        parser.error("--read-only-model-preview cannot be combined with a platform gateway")
    sitl_enabled = args.sitl_planner_url is not None or args.sitl_safety_file is not None
    if args.sitl_single_vehicle_trial and not sitl_enabled:
        parser.error("--sitl-single-vehicle-trial requires isolated SITL mission mode")
    if sitl_enabled and (not args.sitl_planner_url or args.sitl_safety_file is None or not args.run_id
                         or args.platform_url or args.platform_token_file or args.read_only_model_preview
                         or args.exclude_node or os.environ.get("UAV_RUNTIME_DEMO_ENABLED") == "1"):
        parser.error("SITL mission requires both SITL options and --run-id, with no gateway, exclusions or rehearsal")
    preview_model = None
    if args.read_only_model_preview or os.environ.get("UAV_RUNTIME_LOCAL_MODEL_ENABLED", "").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        try:
            preview_model = LocalPreviewModel(ModelPreviewConfig.from_env(os.environ))
        except ValueError as exc:
            parser.error(str(exc))
    routes.RUNTIME_RUN_ID = args.run_id
    source = VehicleRegistry.from_json(args.vehicle_config) if args.vehicle_config else routes.VEHICLE_REGISTRY
    for excluded in args.exclude_node:
        source.get_vehicle(excluded)
    if args.exclude_node or args.vehicle_config:
        routes.VEHICLE_REGISTRY = select_registry(source, [h.config.node_id for h in source.list_vehicles()
                                                          if h.config.node_id not in args.exclude_node])
        routes.RUNTIME_STATE_STORE = RuntimeStateStore(vehicle_registry=routes.VEHICLE_REGISTRY)
    registry = routes.VEHICLE_REGISTRY
    gateway = None
    if args.platform_url:
        if not args.platform_token_file or "UAV-02" not in args.exclude_node:
            parser.error("platform gateway requires --exclude-node UAV-02 and --platform-token-file")
        token = args.platform_token_file.read_text(encoding="utf-8").strip()
        if len(token) < 32 or any(c.isspace() for c in token):
            parser.error("platform token must contain at least 32 non-whitespace characters")
        # Metadata-only fallback: never start this selected registry/session.
        # It keeps the registered remote node visible before its first report.
        remote_registry = select_registry(source, ["UAV-02"])
        remote_store = RuntimeStateStore(vehicle_registry=remote_registry)
        defaults = {"telemetry": remote_store.telemetry_latest(), "vehicles": {"vehicles": remote_registry.vehicle_rows()},
                    "runtime_snapshot": remote_store.runtime_snapshot(), "vehicle_snapshot": remote_store.vehicle_snapshot()}
        gateway = PlatformGateway(args.platform_url, token, default_projections=defaults)
        routes.PLATFORM_GATEWAY = gateway
    telemetry_enabled = not args.read_only_model_preview and (
        os.environ.get("UAV_RUNTIME_TELEMETRY_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
    )
    if sitl_enabled:
        if not telemetry_enabled:
            parser.error("SITL mission requires live local telemetry")
        try:
            routes.SITL_MISSION = SitlMission(args.sitl_planner_url, args.sitl_safety_file,
                                             registry=registry, store=routes.RUNTIME_STATE_STORE,
                                             expected_run_id=args.run_id,
                                             single_vehicle_trial=args.sitl_single_vehicle_trial)
        except ValueError as exc:
            parser.error(str(exc))
    with ExitStack() as resources:
        server = (create_server(preview_model=preview_model, preview_only=args.read_only_model_preview)
                  if preview_model is not None else create_server())
        resources.callback(server.server_close)
        if telemetry_enabled:
            for handle in registry.list_vehicles():
                if handle.config.enabled and handle.config.endpoint.startswith("udpin:127.0.0.1:"):
                    lease = TransportLease(handle.config.endpoint)
                    resources.callback(lease.close)
        # Only this filtered registry owns receivers. Unwind demo, gateway,
        # registry, leases and HTTP in reverse startup order, even on errors.
        resources.callback(registry.stop_all)
        if telemetry_enabled:
            registry.start_all()
        if gateway:
            resources.callback(gateway.close)
            gateway.start()
        demo = None if args.read_only_model_preview else configure_demo()
        if demo is not None:
            resources.callback(demo.close)
        print("uav_runtime_http_bridge listening on http://127.0.0.1:8765/api")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
