"""Classify Qinglan artifacts without joining records merely by scene name."""

import re

from .catalog import QINGLAN_CATALOG_SHA256

_SCENE = "qinglan_city_v1"
_MAP = "qinglan-city-1"
_CATALOG = "qinglan-city-entities-v1"
_GEOMETRY = "qinglan-geometry-2"
# SDF of the isolated apron-box trial, not the parent physical world or its manifest.
_MOTION_WORLD = "fbced215477c05129db7d5f57053c1c48037bd81b388a3bae2b8c5c9f827f028"


def _demo_source(payload: dict) -> tuple[str, list[str]]:
    runs = payload.get("runs")
    if not isinstance(runs, list) or not 1 <= len(runs) <= 8:
        raise ValueError("demo_runs_required")
    run_ids = []
    source_id = None
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("invalid_demo_run")
        run_id, frames = run.get("run_id"), run.get("frames")
        if (not isinstance(run_id, str) or not run_id.strip() or run_id in run_ids
                or not isinstance(frames, list) or not frames):
            raise ValueError("invalid_demo_run")
        run_ids.append(run_id)
        for frame in frames:
            snapshot = frame.get("snapshot") if isinstance(frame, dict) else None
            if not isinstance(snapshot, dict) or snapshot.get("frame") != {"type": "ENU"}:
                raise ValueError("demo_enu_required")
            source = snapshot.get("source")
            if (not isinstance(source, dict) or source.get("kind") != "demo"
                    or source.get("id") not in ("qinglan-streets", "qinglan-fleet-lab")
                    or source_id is not None and source_id != source["id"]):
                raise ValueError("demo_source_mismatch")
            source_id = source["id"]
    return source_id, run_ids


def research_identity(kind: str, payload: dict) -> dict:
    """Return only the identity bound by this profile; null means not bound.

    The demo's policy-source hash and the memory catalog's semantic hash are
    neither a replay byte digest nor evidence of shared physical coordinates.
    """
    if not isinstance(payload, dict):
        raise ValueError("research_object_required")
    if (payload.get("execution_authorized", False) is not False
            or payload.get("live", False) is not False
            or payload.keys() & {"plan_id", "source", "source_kind", "frame", "clock", "catalog_id",
                                 "world_sha256", "georeferenced", "geometry_sha256", "source_geometry_sha256"}):
        raise ValueError("research_profile_mismatch")
    identity = {
        "kind": kind, "scene_id": _SCENE, "map_version": _MAP,
        "catalog_id": None, "catalog_sha256": None, "geometry_version": None,
        "geometry_sha256": None, "world_sha256": None, "live": False, "execution_authorized": False,
    }
    if kind == "distributed-lab-v1":
        m = payload.get("manifest")
        keys = ("experiment_id", "run_id", "task_id", "revision", "case_id", "profile", "policy", "seed")
        if (payload.get("schema") != kind or payload.get("mode") != "isolated_fake"
                or payload.get("live") is not False or payload.get("execution_authorized") is not False
                or not isinstance(m, dict) or not all(k in m for k in keys)
                or m.get("source") != "fictional_logical_work" or m.get("clock") != "relative_ms"
                or payload.keys() & {"world", "format", "scene_id", "map_version", "catalog", "run_id"}):
            raise ValueError("lab_identity_mismatch")
        return dict(identity, source=m["source"], mode=payload["mode"], scene_id=None, map_version=None,
                    frame=None, clock=m["clock"], cut=m.get("cut", "A"), load=m.get("load", "quiet"),
                    **{k: m[k] for k in keys})
    if kind == "distributed-research-trace-v1":
        manifest = payload.get("manifest")
        keys = ("experiment_id", "run_id", "task_id", "revision", "unit_id", "case_id")
        if (payload.get("schema") != kind or payload.get("execution_authorized") is not False
                or payload.get("mode") not in ("isolated_fake", "light_demo")
                or not isinstance(manifest, dict) or not all(k in manifest for k in keys)
                or manifest.get("source") != "fictional_logical_work" or manifest.get("clock") != "relative_ms"
                or payload.keys() & {"world", "format", "scene_id", "map_version", "catalog", "run_id"}):
            raise ValueError("trace_identity_mismatch")
        return dict(identity, source=manifest["source"], mode=payload["mode"], scene_id=None,
                    map_version=None, frame=None, clock=manifest["clock"], **{k: manifest[k] for k in keys})

    if kind == "qinglan-history-v1":
        # An evaluation ledger does not bind a city, map, world, or vehicle run.
        if (payload.get("execution_authorized") is not False
                or not isinstance(payload.get("paired_scores"), list)
                or payload.keys() & {"scene_id", "scene", "map_version", "world", "format", "schema",
                                     "catalog", "catalog_sha256", "geometry_version", "run_id"}
                or any(not isinstance(payload.get(k), str) or not re.fullmatch("[0-9a-f]{64}", payload[k])
                       for k in ("protocol_digest", "ledger_digest", "baseline_sha256"))):
            raise ValueError("holdout_identity_mismatch")
        return dict(identity, source="synthetic_planar_demo", scene_id=None, map_version=None,
                    frame=None, clock="duration_ms", protocol_digest=payload["protocol_digest"],
                    ledger_digest=payload["ledger_digest"], baseline_sha256=payload["baseline_sha256"])

    if kind == "task-draft-v1":
        sid = payload.get("session_id")
        if (payload.get("schema") != kind or payload.get("mode") != "research_draft"
                or payload.get("execution_authorized") is not False or not isinstance(sid, str) or not sid
                or "plan" not in payload or payload["plan"] is not None
                or payload.get("catalog") != {"scene_id": _SCENE, "map_version": _MAP, "catalog_id": _CATALOG}
                or payload.get("catalog_sha256") != QINGLAN_CATALOG_SHA256):
            raise ValueError("draft_identity_mismatch")
        return dict(identity, source="research_draft", frame=None, clock="turn_index",
                    catalog_id=_CATALOG, catalog_sha256=QINGLAN_CATALOG_SHA256,
                    catalog_digest_kind="sorted_json_sha256")

    if kind == "task-memory-replay-v1":
        catalog = payload.get("catalog")
        dialogue = payload.get("dialogue_id")
        if (payload.get("schema") != kind or payload.get("mode") != "offline_replay"
                or payload.get("execution_authorized") is not False
                or not isinstance(dialogue, str) or not dialogue.strip()
                or catalog != {"scene_id": _SCENE, "map_version": _MAP, "catalog_id": _CATALOG}
                or payload.get("catalog_sha256") != QINGLAN_CATALOG_SHA256
                or payload.keys() & {"scene_id", "map_version", "geometry_version", "world", "format"}):
            raise ValueError("memory_identity_mismatch")
        return dict(identity, source="offline_replay", frame=None, clock="turn_index",
                    dialogue_id=dialogue, catalog_id=_CATALOG, catalog_sha256=QINGLAN_CATALOG_SHA256,
                    catalog_digest_kind="sorted_json_sha256")

    if kind == "qinglan-replay-v1":
        if (payload.get("format") != kind or payload.get("execution_authorized") is not False
                or payload.get("scene_id") != _SCENE or payload.get("map_version") != _MAP
                or payload.get("geometry_version") != _GEOMETRY
                or payload.keys() & {"catalog", "catalog_sha256", "world", "schema", "mode", "run_id"}):
            raise ValueError("demo_identity_mismatch")
        source, run_ids = _demo_source(payload)
        return dict(identity, source=source, source_kind="demo", frame="ENU",
                    clock="relative_ms", geometry_version=_GEOMETRY, run_ids=run_ids)

    if kind == "qinglan-motion":
        run_id, binary = payload.get("run_id"), payload.get("binary")
        if (payload.get("scene") != _SCENE or payload.get("map_version") != _MAP
                or payload.get("world") != _MOTION_WORLD
                or not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id)
                or not isinstance(binary, str) or not re.fullmatch("[0-9a-f]{64}", binary)
                or payload.keys() & {"scene_id", "catalog", "catalog_sha256", "geometry_version",
                                     "schema", "format", "mode"}):
            raise ValueError("motion_identity_mismatch")
        return dict(identity, source="isolated_sitl", frame="NED", georeferenced=False,
                    clock="sim_us", run_id=run_id, world_sha256=_MOTION_WORLD, binary_sha256=binary)

    raise ValueError("unsupported_research_kind")
