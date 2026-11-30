"""Loopback, non-authorizing proposal source for the pinned three-node SITL demo."""
from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path

from .sitl_three_stations import (
    GEOMETRY_SCREEN_M, MAP_VERSION, NODE_IDS, OBJECTIVE, SCENE_ID,
    SCENE_SHA256, SEPARATION_REFERENCE_M, WORLD_SHA256, _canonical, _clearance, build_reference,
)

PATH = "/api/algorithm/sitl-preview"
MAX_BYTES = 65536
IDENTITY = ("snapshot_id", "simulation_run_id", "safety_evidence_id",
            "scene_id", "map_version", "coordinate_frame", "world_sha256")
AXES = ("north_m", "east_m", "down_m")
PINNED = {"scene_id": SCENE_ID, "map_version": MAP_VERSION, "coordinate_frame": "scene_ned",
          "world_sha256": WORLD_SHA256}


def _decode_json(raw):
    # Keep the service standard-library-only for an existing offline Runtime host.
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("SITL_DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("SITL_NONFINITE_JSON")

    def finite_float(value):
        decoded = float(value)
        if not math.isfinite(decoded):
            return reject_constant(value)
        return decoded

    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=reject_constant,
                      parse_float=finite_float)


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 160 and value == value.strip()


def _position(value):
    try:
        if (isinstance(value, dict) and set(value) == set(AXES)
                and all(type(value[k]) in (int, float) and math.isfinite(value[k]) for k in AXES)):
            return tuple(value[k] for k in AXES)
    except OverflowError:
        pass
    return None


def _observe_fleet(context):
    fleet = context.get("fleet")
    if not isinstance(fleet, list) or len(fleet) != len(NODE_IDS):
        return "SITL_THREE_NODES_REQUIRED", {}
    positions = {}
    for row in fleet:
        if not isinstance(row, dict):
            return "SITL_THREE_NODES_REQUIRED", {}
        node = row.get("node_id")
        if not isinstance(node, str) or node not in NODE_IDS or node in positions:
            return "SITL_THREE_NODES_REQUIRED", {}
        if row.get("connected") is not True or row.get("stale") is not False:
            return "SITL_NODE_OFFLINE_OR_STALE", {}
        if row.get("armed") is not False or row.get("landed") is not True:
            return "SITL_NODE_NOT_LANDED_AND_DISARMED", {}
        spatial = row.get("spatial")
        if (not isinstance(spatial, dict) or spatial.get("frame") != "scene_ned"
                or spatial.get("public_position_usable") is not True
                or not _text(spatial.get("sample_timestamp"))
                or any(type(spatial.get(k)) is not int or spatial[k] < 0
                       for k in ("position_sequence", "position_epoch"))):
            return "SITL_CALIBRATED_POSITION_REQUIRED", {}
        point = _position(spatial.get("position_m"))
        if point is None:
            return "SITL_CALIBRATED_POSITION_REQUIRED", {}
        positions[node] = point[:2]
    return None, positions


def _observed_starts_clear(scene, reference, positions):
    polygon = scene["coverage_areas"][0]["polygon"]
    bounds = [(min(v[k] for v in polygon), max(v[k] for v in polygon)) for k in AXES[:2]]
    staged = positions.copy()
    for sortie in reference["nominal_routes"]:
        node = sortie["node_id"]
        start = staged[node]
        goal = tuple(sortie["nominal_polyline"][2][v] for v in AXES[:2])
        pad = tuple(sortie["launch_position_m"][v] for v in AXES[:2])
        parked = {key: value for key, value in staged.items() if key != node}
        for a, b in ((start, goal), (goal, pad)):
            if not all(lo <= v <= hi for p in (a, b) for v, (lo, hi) in zip(p, bounds, strict=True)):
                return False
            nfz, obstacle, sep = _clearance(a, b, scene, parked)
            if min(nfz[0], obstacle[0]) < GEOMETRY_SCREEN_M or sep[0] < SEPARATION_REFERENCE_M:
                return False
        staged[node] = pad
    return True


def propose(payload, *, approved, reference, scene):
    """Bind the computed review to the context; never mint approval or run evidence."""
    outer = payload if isinstance(payload, dict) else {}
    raw = outer.get("context")
    context = deepcopy(raw) if isinstance(raw, dict) else {}
    proposal = {"schema_version": "0.2", "execution_authorized": False, "status": "rejected",
                **{k: context[k] for k in IDENTITY if k in context}}
    bundle = {"proposal": proposal, "context": context}

    def reject(reason):
        proposal["reason_code"] = reason
        return bundle

    if set(outer) != {"contract_version", "objective", "context"} or outer["contract_version"] != "1.0":
        return reject("SITL_REQUEST_CONTRACT_UNSUPPORTED")
    if not all(_text(context.get(k)) for k in IDENTITY):
        return reject("SITL_RUNTIME_CONTEXT_REQUIRED")
    if any(context[k] != value for k, value in PINNED.items()):
        return reject("SITL_SCENE_OR_WORLD_MISMATCH")
    objective = outer["objective"]
    if not isinstance(objective, str) or objective.strip().removesuffix("。") != OBJECTIVE.removesuffix("。"):
        return reject("SITL_OBJECTIVE_UNSUPPORTED")
    if "waypoints" in context:
        return reject("SITL_EXTERNAL_WAYPOINTS_REFUSED")
    if (not isinstance(approved, dict) or approved.get("contract_version") != "1.0"
            or approved.get("status") != "approved"
            or approved.get("evidence_id") != context["safety_evidence_id"]
            or any(approved.get(k) != v for k, v in PINNED.items())):
        return reject("SITL_SIMULATION_APPROVAL_REQUIRED")
    error, positions = _observe_fleet(context)
    if error:
        return reject(error)
    if not _observed_starts_clear(scene, reference, positions):
        return reject("SITL_OBSERVED_STARTS_FAIL_STATIC_SCREEN")
    template = reference["proposal_template"]
    context["waypoints"] = deepcopy(reference["waypoints"])
    proposal.update(
        status="proposed", reason_code="SITL_SERIAL_STATIONS_SELECTED", mission_id=reference["candidate_id"] + "-"
        + sha256(_canonical({k: context[k] for k in IDENTITY})).hexdigest()[:12],
        candidate_id=reference["candidate_id"], explanation=(
            "根据固定仿真世界计算三个独立分区点，枚举并筛除不符合名义静态边界的分工。"
            "选择总水平往返最短的分工；一架完成返回降落后再启动下一架。"
            "此提案不表示实飞、安全授权或巡检完成。"
        ),
        assignments=deepcopy(template["assignments"]), execution_order=deepcopy(template["execution_order"]),
        unassigned_tasks=[],
    )
    return bundle


def _document(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("SITL_FILE_TOO_LARGE")
    return _decode_json(raw)


def create_server(port, *, scene_path, world_path, safety_file):
    """Read the same simulation file as Runtime. Runtime verifies the full schedule."""
    reference = build_reference(scene_path, world_path)
    scene_bytes = scene_path.read_bytes().replace(b"\r\n", b"\n")
    if sha256(scene_bytes).hexdigest() != SCENE_SHA256:
        raise ValueError("SITL_SCENE_HASH_MISMATCH")
    scene = _decode_json(scene_bytes)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def reply(self, status, result):
            body = _canonical(result)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if (self.path != PATH or self.headers.get_all("Host", []) != [f"127.0.0.1:{self.server.server_port}"]
                    or self.headers.get("Origin")):
                return self.reply(403, {"error": "SITL_PREVIEW_LOOPBACK_ONLY"})
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit()
                    or len(lengths[0]) > 5 or not 0 < int(lengths[0]) <= MAX_BYTES):
                return self.reply(400, {"error": "SITL_JSON_REQUEST_REQUIRED"})
            try:
                payload = _decode_json(self.rfile.read(int(lengths[0])))
            except (ValueError, OSError, RecursionError):
                return self.reply(400, {"error": "SITL_JSON_INVALID"})
            try:
                approved = _document(safety_file)
            except (OSError, ValueError, UnicodeError, RecursionError):
                approved = None
            return self.reply(200, propose(payload, approved=approved, reference=reference, scene=scene))

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--scene", type=Path, required=True)
    cli.add_argument("--world", type=Path, required=True)
    cli.add_argument("--safety-file", type=Path, required=True)
    cli.add_argument("--port", type=int, default=18766)
    args = cli.parse_args()
    with create_server(args.port, scene_path=args.scene, world_path=args.world, safety_file=args.safety_file) as server:
        print(f"SITL proposal provider (no execution): http://127.0.0.1:{server.server_port}{PATH}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
