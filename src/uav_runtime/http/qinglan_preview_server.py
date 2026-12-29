"""Opt-in loopback intent preview for the independent Qinglan City demo."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Any

from uav_runtime.http.intent_resolution import resolve_preview_intent
from uav_runtime.http.local_model_preview import LocalPreviewModel, PREVIEW_PATH
from uav_runtime.http.model_preview_config import ModelPreviewConfig
from uav_runtime.http.planner_preview import prepare_plan_preview
from uav_runtime.research.drafts import DRAFT_PATHS, DraftError, TaskDrafts


DEFAULT_PORT = 18767
MAX_CATALOG_BYTES = 256 * 1024
MAX_REQUEST_BYTES = 4096
MAX_OBJECTIVE_CHARS = 1000
_IDENTITY = {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1",
             "catalog_id": "qinglan-city-entities-v1"}
_ROLE_FIELDS = ("preview_only_entity_ids", "reference_only_entity_ids")
_ORIGINS = frozenset(f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (5178, 5179))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _decode_json(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)


def _city_scene(catalog: Any) -> dict[str, Any]:
    if (not isinstance(catalog, dict) or catalog.get("catalog_version") != "1.0"
            or any(catalog.get(key) != expected for key, expected in _IDENTITY.items())):
        raise ValueError("qinglan_catalog_identity_mismatch")
    if any(not isinstance(catalog.get(field), list) or not catalog[field] for field in _ROLE_FIELDS):
        raise ValueError("qinglan_catalog_roles_required")
    # Drawn geometry belongs to 3D. Only the semantic catalog enters inference;
    # a positive selection can never become a physical target in this process.
    scene = {
        "scene_id": _IDENTITY["scene_id"], "map_version": _IDENTITY["map_version"], "targets": [],
        "intent_catalog": {**_IDENTITY, "contract_version": "1.0", "entries": catalog.get("catalog"),
                           **{field: catalog[field] for field in _ROLE_FIELDS}},
    }
    check = resolve_preview_intent("", scene_id=_IDENTITY["scene_id"], scene=scene)
    if check.catalog is None:
        raise ValueError(check.reason_code)
    return scene


class QinglanPreview:
    """Request-independent, operator-supplied catalog; no flight or live state."""

    def __init__(self, catalog_file: Path, *, model: LocalPreviewModel, enable_task_drafts: bool = False,
                 draft_model: bool = False) -> None:
        if draft_model and not enable_task_drafts:
            raise ValueError("--draft-model requires --enable-task-drafts")
        try:
            with catalog_file.open("rb") as stream:
                raw = stream.read(MAX_CATALOG_BYTES + 1)
        except OSError as exc:
            raise ValueError("qinglan_catalog_unreadable") from exc
        if not 0 < len(raw) <= MAX_CATALOG_BYTES:
            raise ValueError("qinglan_catalog_size_invalid")
        try:
            catalog = _decode_json(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError("qinglan_catalog_invalid_json") from exc
        self._scene = _city_scene(catalog)
        self._model = model
        self.drafts = TaskDrafts(catalog, model=model if draft_model else None) if enable_task_drafts else None

    def preview(self, objective: str) -> dict[str, Any]:
        resolution = resolve_preview_intent(objective, scene_id=_IDENTITY["scene_id"], scene=self._scene)
        selection = self._model.select(objective, resolution, preserve_explicit_roles=True)
        return prepare_plan_preview(objective, resolution=resolution, selection=selection).response()


def _handler(preview: QinglanPreview) -> type[BaseHTTPRequestHandler]:
    class QinglanPreviewHandler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, _format: str, *args: Any) -> None:
            # No browser objective, model text, or malformed URL in the log.
            pass

        def _trusted(self) -> bool:
            port = self.server.server_port
            host = self.headers.get_all("Host", [])
            origin = self.headers.get_all("Origin", [])
            return (self.client_address[0] == "127.0.0.1"
                    and host in ([f"127.0.0.1:{port}"], [f"localhost:{port}"])
                    and (not origin or (len(origin) == 1 and origin[0] in _ORIGINS)))

        def _reply(self, status: int, body: dict[str, Any] | None = None, *, preflight: bool = False) -> None:
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8") if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if status != 204:
                self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Origin")
            origin = self.headers.get("Origin")
            if origin in _ORIGINS and self._trusted():
                self.send_header("Access-Control-Allow-Origin", origin)
            if preflight:
                self.send_header("Access-Control-Allow-Methods", "POST")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            if self.command != "HEAD" and data:
                self.wfile.write(data)

        def _refuse(self, status: int, error: str) -> None:
            self._reply(status, {"error": error, "execution_authorized": False})

        def _preview_path_allowed(self) -> bool:
            if not self._trusted():
                self._refuse(403, "qinglan_preview_loopback_required")
                return False
            if self.path != PREVIEW_PATH and not (self.path in DRAFT_PATHS and preview.drafts is not None):
                self._refuse(404, "qinglan_preview_only")
                return False
            return True

        def do_OPTIONS(self) -> None:
            if not self._preview_path_allowed():
                return
            headers = self.headers.get_all("Access-Control-Request-Headers", [])
            if (self.headers.get_all("Access-Control-Request-Method", []) != ["POST"]
                    or len(headers) > 1 or (headers and headers[0].strip().lower() != "content-type")):
                self._refuse(403, "qinglan_preview_only")
                return
            self._reply(204, preflight=True)

        def do_POST(self) -> None:
            if not self._preview_path_allowed():
                return
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(self.headers.get_all("Content-Type", [])) != 1
                    or self.headers.get_content_type() != "application/json"):
                self._refuse(415, "json_content_type_required")
                return
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                    or len(lengths[0]) > 4 or not 1 <= int(lengths[0]) <= MAX_REQUEST_BYTES):
                self._refuse(400, "invalid_preview_body_length")
                return
            try:
                length = int(lengths[0])
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("incomplete JSON body")
                payload = _decode_json(raw)
            except (ValueError, RecursionError, TimeoutError):
                self._refuse(400, "invalid_json")
                return
            if self.path in DRAFT_PATHS and preview.drafts is not None:
                try:
                    self._reply(200, preview.drafts.handle(self.path, payload))
                except DraftError as exc:
                    self._refuse(exc.status, str(exc))
                return
            objective = payload.get("objective") if isinstance(payload, dict) and set(payload) == {"objective"} else None
            if (not isinstance(objective, str) or not 1 <= len(objective) <= MAX_OBJECTIVE_CHARS
                    or not objective.strip() or any(0xD800 <= ord(char) <= 0xDFFF for char in objective)):
                self._refuse(400, "qinglan_preview_objective_only")
                return
            self._reply(200, preview.preview(objective))

        def do_GET(self) -> None:
            self._refuse(405, "qinglan_preview_only")

        do_HEAD = do_PUT = do_PATCH = do_DELETE = do_GET

    return QinglanPreviewHandler


def create_server(preview: QinglanPreview, *, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    if type(port) is not int or not 1024 <= port <= 65535 or port == 8765:
        raise ValueError("use a separate unprivileged port, not the LIVE Runtime port 8765")
    return ThreadingHTTPServer(("127.0.0.1", port), _handler(preview))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-file", type=Path, required=True, help="Trusted 3D Qinglan City catalog JSON")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--enable-task-drafts", action="store_true",
                        help="Enable isolated, session-local Qinglan drafts (no execution)")
    parser.add_argument("--draft-model", action="store_true",
                        help="Ask the local model for edits to the last adopted draft; requires --enable-task-drafts")
    args = parser.parse_args(argv)
    try:
        preview = QinglanPreview(args.catalog_file, model=LocalPreviewModel(ModelPreviewConfig.from_env(os.environ)),
                                 enable_task_drafts=args.enable_task_drafts, draft_model=args.draft_model)
        server = create_server(preview, port=args.port)
    except ValueError as exc:
        parser.error(str(exc))
    except OSError:
        parser.error("could not bind the separate city preview port on IPv4 loopback")
    with server:
        print(f"Qinglan preview only: http://127.0.0.1:{args.port}{PREVIEW_PATH}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
