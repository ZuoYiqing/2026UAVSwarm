#!/usr/bin/env python3
"""Machine-readable PX4/Gazebo health evidence for the three-UAV harness."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

try:
    from . import harness
    from .evidence import freshness, timestamp_seconds
    from .gazebo_evidence import probe_clock, server_identity, capture_poses
    from .ground_reference import from_managed_world, world_file_revision
except ImportError:  # Direct script execution adds this directory to sys.path.
    import harness  # type: ignore
    from evidence import freshness, timestamp_seconds
    from gazebo_evidence import probe_clock, server_identity, capture_poses
    from ground_reference import from_managed_world, world_file_revision


DEFAULT_STABILITY_WINDOW_S = 10.0
HEARTBEAT_MAX_AGE_S = 2.5
TELEMETRY_MAX_AGE_S = 1.5

# Renew every 6 s. Allow for a slow probe and publication jitter while
# preserving the Gazebo sample time and the per-vehicle freshness checks.
INTEGRATED_EVIDENCE_TTL_MS = 15_000
STANDALONE_EVIDENCE_TTL_MS = 5_000
HEALTH_MODES = {"standalone", "integrated"}


def _message_type(message: Any) -> str:
    getter = getattr(message, "get_type", None)
    return str(getter()) if callable(getter) else ""


def _source_ids(message: Any) -> tuple[int | None, int | None]:
    system_getter = getattr(message, "get_srcSystem", None)
    component_getter = getattr(message, "get_srcComponent", None)
    system_id = system_getter() if callable(system_getter) else None
    component_id = component_getter() if callable(component_getter) else None
    return (
        None if system_id is None else int(system_id),
        None if component_id is None else int(component_id),
    )


def probe_mavlink_stream(
    endpoint: str,
    timeout_s: float,
    stability_window_s: float,
) -> dict[str, Any]:
    """Observe one endpoint without sending flight-control commands."""
    try:
        from pymavlink import mavutil  # type: ignore
    except ImportError:
        return {
            "heartbeat_fresh": False,
            "telemetry_fresh": False,
            "reason": "pymavlink_missing",
            "evidence": {},
        }

    connection = None
    started = time.monotonic()
    first_heartbeat_at: float | None = None
    last_heartbeat_at: float | None = None
    last_telemetry_at: float | None = None
    last_seen: str | None = None
    heartbeat_timestamp: str | None = None
    position_timestamp: str | None = None
    heartbeat_count = 0
    telemetry_count = 0
    source_ids: set[tuple[int | None, int | None]] = set()
    error: str | None = None
    try:
        connection = mavutil.mavlink_connection(
            endpoint,
            timeout=max(float(timeout_s), 0.1),
        )
        connect_deadline = started + max(float(timeout_s), 0.1)
        final_deadline: float | None = None
        while True:
            now = time.monotonic()
            deadline = final_deadline if final_deadline is not None else connect_deadline
            if now >= deadline:
                break
            message = connection.recv_match(
                type=None,
                blocking=True,
                timeout=max(min(deadline - now, 0.5), 0.01),
            )
            if message is None:
                continue
            now = time.monotonic()
            message_type = _message_type(message)
            system_id, component_id = _source_ids(message)
            if message_type == "HEARTBEAT":
                source_ids.add((system_id, component_id))
                heartbeat_count += 1
                first_heartbeat_at = (
                    now if first_heartbeat_at is None else first_heartbeat_at
                )
                last_heartbeat_at = now
                last_seen = harness.utc_now()
                heartbeat_timestamp = last_seen
                if final_deadline is None:
                    final_deadline = (
                        first_heartbeat_at
                        + max(float(stability_window_s), 0.0)
                        + HEARTBEAT_MAX_AGE_S
                    )
            elif message_type == "LOCAL_POSITION_NED":
                source_ids.add((system_id, component_id))
                telemetry_count += 1
                last_telemetry_at = now
                last_seen = harness.utc_now()
                position_timestamp = last_seen

            if first_heartbeat_at is None or last_heartbeat_at is None:
                continue
            heartbeat_span_s = last_heartbeat_at - first_heartbeat_at
            heartbeat_age_s = now - last_heartbeat_at
            telemetry_age_s = (
                None if last_telemetry_at is None else now - last_telemetry_at
            )
            if (
                heartbeat_span_s >= max(float(stability_window_s), 0.0)
                and heartbeat_age_s <= HEARTBEAT_MAX_AGE_S
                and telemetry_count >= 2
                and telemetry_age_s is not None
                and telemetry_age_s <= TELEMETRY_MAX_AGE_S
            ):
                break
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            close()

    finished = time.monotonic()
    heartbeat_span_s = (
        0.0
        if first_heartbeat_at is None or last_heartbeat_at is None
        else max(0.0, last_heartbeat_at - first_heartbeat_at)
    )
    heartbeat_age_s = (
        None
        if last_heartbeat_at is None
        else max(0.0, finished - last_heartbeat_at)
    )
    telemetry_age_s = (
        None
        if last_telemetry_at is None
        else max(0.0, finished - last_telemetry_at)
    )
    heartbeat_fresh = bool(
        error is None
        and heartbeat_count >= 2
        and heartbeat_span_s >= max(float(stability_window_s), 0.0)
        and heartbeat_age_s is not None
        and heartbeat_age_s <= HEARTBEAT_MAX_AGE_S
    )
    telemetry_fresh = bool(
        error is None
        and telemetry_count >= 2
        and telemetry_age_s is not None
        and telemetry_age_s <= TELEMETRY_MAX_AGE_S
    )
    reason = "ok"
    if error:
        reason = "endpoint_in_use" if "address already in use" in error.lower() else "mavlink_probe_failed"
    elif not heartbeat_fresh:
        reason = "heartbeat_stale"
    elif not telemetry_fresh:
        reason = "telemetry_stale"
    return {
        "heartbeat_fresh": heartbeat_fresh,
        "telemetry_fresh": telemetry_fresh,
        "observed_system_ids": sorted(
            system_id for system_id, _ in source_ids if system_id is not None
        ),
        "observed_component_ids": sorted(
            component_id for _, component_id in source_ids if component_id is not None
        ),
        "last_seen": last_seen,
        "heartbeat_timestamp": heartbeat_timestamp,
        "position_timestamp": position_timestamp,
        "reason": reason,
        "evidence": {
            "heartbeat_count": heartbeat_count,
            "heartbeat_span_s": round(heartbeat_span_s, 3),
            "last_heartbeat_age_s": (
                None if heartbeat_age_s is None else round(heartbeat_age_s, 3)
            ),
            "local_position_ned_count": telemetry_count,
            "last_telemetry_age_s": (
                None if telemetry_age_s is None else round(telemetry_age_s, 3)
            ),
            "probe_duration_s": round(finished - started, 3),
            "error": error,
        },
    }


_SIM_BLOCK_RE = re.compile(r"\bsim\s*\{(?P<body>.*?)\}", re.DOTALL)
_SEC_RE = re.compile(r"\bsec:\s*(-?\d+)")
_NSEC_RE = re.compile(r"\bnsec:\s*(-?\d+)")


def parse_gazebo_clock_samples(output: str) -> list[float]:
    """Extract Gazebo Clock.sim values from protobuf text output."""
    samples: list[float] = []
    for match in _SIM_BLOCK_RE.finditer(output):
        body = match.group("body")
        sec = _SEC_RE.search(body)
        nsec = _NSEC_RE.search(body)
        if sec is None:
            continue
        samples.append(
            int(sec.group(1))
            + (int(nsec.group(1)) if nsec is not None else 0) / 1_000_000_000
        )
    return samples


def probe_gazebo_clock(world_name: str, timeout_s: float, *, duration_s: float = 2.0) -> dict[str, Any]:
    return probe_clock(world_name, timeout_s, duration_s=duration_s)


def _failed_probe(reason: str, exc: Exception) -> dict[str, Any]:
    return {
        "heartbeat_fresh": False,
        "telemetry_fresh": False,
        "observed_system_ids": [],
        "observed_component_ids": [],
        "last_seen": None,
        "reason": reason,
        "evidence": {"error": f"{type(exc).__name__}: {exc}"},
    }


def _runtime_telemetry_probes(
    manifest: dict[str, Any],
    runtime_telemetry: dict[str, Any] | None,
    *,
    run_id: str | None = None,
    now: float | None = None,
) -> dict[str, dict[str, Any]]:
    if now is None:
        now = time.time()
    envelope_reason = "runtime_telemetry_missing"
    if isinstance(runtime_telemetry, dict):
        valid, reason, _ = freshness(runtime_telemetry, now=now)
        envelope_reason = "ok" if valid else f"runtime_telemetry_{reason}"
        if runtime_telemetry.get("scene_id") != manifest["scene_id"]:
            envelope_reason = "runtime_telemetry_scene_mismatch"
        if run_id is not None and runtime_telemetry.get("run_id") != run_id:
            envelope_reason = "runtime_telemetry_run_mismatch"
    rows = (
        runtime_telemetry.get("vehicles", [])
        if isinstance(runtime_telemetry, dict)
        else []
    )
    if not isinstance(rows, list):
        rows = []
    by_node: dict[str, dict[str, Any]] = {}
    duplicate_nodes: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not row.get("node_id"):
            continue
        node_id = str(row["node_id"])
        if node_id in by_node:
            duplicate_nodes.add(node_id)
        by_node[node_id] = row
    probes: dict[str, dict[str, Any]] = {}
    for vehicle in manifest["vehicles"]:
        node_id = str(vehicle["node_id"])
        row = by_node.get(node_id)
        if envelope_reason != "ok":
            probes[node_id] = _failed_probe(envelope_reason, ValueError(envelope_reason))
            continue
        if row is None:
            probes[node_id] = _failed_probe(
                "runtime_telemetry_missing",
                RuntimeError(f"Runtime did not provide telemetry for {node_id}"),
            )
            continue
        if node_id in duplicate_nodes:
            probes[node_id] = _failed_probe(
                "runtime_telemetry_duplicate",
                RuntimeError(f"Runtime provided duplicate telemetry for {node_id}"),
            )
            continue
        try:
            observed_system_ids = (
                [int(row["system_id"])] if row.get("system_id") is not None else []
            )
            observed_component_ids = (
                [int(row["component_id"])]
                if row.get("component_id") is not None
                else []
            )
        except (TypeError, ValueError) as exc:
            probes[node_id] = _failed_probe("runtime_telemetry_invalid", exc)
            continue
        if (type(row.get("heartbeat_fresh")) is not bool
                or type(row.get("telemetry_fresh")) is not bool
                or row.get("endpoint") != vehicle["command_endpoint"]):
            probes[node_id] = _failed_probe("runtime_telemetry_invalid", ValueError("boolean_or_endpoint_mismatch"))
            continue
        try:
            heartbeat_age = now - timestamp_seconds(row["heartbeat_timestamp"])
            telemetry_age = now - timestamp_seconds(row["position_timestamp"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            probes[node_id] = _failed_probe("runtime_telemetry_invalid", exc)
            continue
        heartbeat_fresh = row["heartbeat_fresh"] and -0.1 <= heartbeat_age <= HEARTBEAT_MAX_AGE_S
        telemetry_fresh = row["telemetry_fresh"] and -0.1 <= telemetry_age <= TELEMETRY_MAX_AGE_S
        probes[node_id] = {
            "heartbeat_fresh": heartbeat_fresh,
            "telemetry_fresh": telemetry_fresh,
            "observed_system_ids": observed_system_ids,
            "observed_component_ids": observed_component_ids,
            "last_seen": row.get("last_seen"),
            "reason": "ok" if heartbeat_fresh and telemetry_fresh else "runtime_telemetry_stale",
            "evidence": {
                "source": "runtime",
                "runtime_status": row.get("status"),
                "runtime_evidence": row.get("evidence", {}),
                "last_heartbeat_age_s": round(heartbeat_age, 3),
                "last_telemetry_age_s": round(telemetry_age, 3),
            },
        }
    return probes


def collect_health(
    manifest: dict[str, Any],
    *,
    timeout_s: float,
    stability_window_s: float = DEFAULT_STABILITY_WINDOW_S,
    mode: str = "standalone",
    runtime_telemetry: dict[str, Any] | None = None,
    runtime_telemetry_provider: Callable[[], dict[str, Any] | None] | None = None,
    mavlink_probe: Callable[[str, float, float], dict[str, Any]] = probe_mavlink_stream,
    clock_probe: Callable[..., dict[str, Any]] = probe_gazebo_clock,
    model_probe: Callable[[], set[str]] | None = None,
    world_probe: Callable[[], list[str]] = harness._running_gazebo_worlds,
    identity_reader: Callable[[int], harness.ProcessIdentityReadResult] | None = None,
    now_provider: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Collect simulator evidence, using a UTC epoch clock for freshness checks."""
    if mode not in HEALTH_MODES:
        raise ValueError(f"unsupported health mode: {mode}")
    state = harness.read_state() or {}
    processes = list(state.get("processes", []))
    now_provider = now_provider or time.time

    vehicles = list(manifest["vehicles"])
    probe_rows: dict[str, dict[str, Any]] = {}
    expected_world = str(manifest["world_name"])
    worlds = world_probe()
    reference = None
    revision = None
    ground_reference_status = "world_ambiguous"
    if set(worlds) == {expected_world}:
        # Even a fresh CLI process should finish disk I/O before sampling live evidence.
        try:
            revision = world_file_revision(manifest)
            reference = from_managed_world(manifest, state, revision=revision)
            ground_reference_status = "available"
        except (OSError, ValueError) as exc:
            ground_reference_status = f"{type(exc).__name__}:{exc}"

    source_timestamp = datetime.fromtimestamp(now_provider(), timezone.utc).isoformat()
    def current_models() -> set[str]:
        if model_probe is not None:
            return model_probe()
        # A loaded three-camera world may run below real time; 50 ms of wall
        # time can miss every pose update and falsely report all models gone.
        return {str(p["name"]) for message in capture_poses(expected_world, 2.0)
                for p in message.get("pose", []) if "name" in p}

    with ThreadPoolExecutor(max_workers=len(vehicles) + 2) as executor:
        clock_future = executor.submit(clock_probe, expected_world, timeout_s,
            duration_s=max(2.0, stability_window_s if mode == "standalone" else 2.0))
        model_future = executor.submit(current_models)
        if mode == "standalone":
            futures = {
                str(vehicle["node_id"]): executor.submit(
                    mavlink_probe,
                    str(vehicle["command_endpoint"]),
                    timeout_s,
                    stability_window_s,
                )
                for vehicle in vehicles
            }
            for node_id, future in futures.items():
                try:
                    probe_rows[node_id] = future.result()
                except Exception as exc:
                    probe_rows[node_id] = _failed_probe("mavlink_probe_failed", exc)
        try:
            clock = clock_future.result()
        except Exception as exc:
            clock = {"clock_advancing": False, "reason": "gazebo_clock_probe_failed",
                     "evidence": {"error": f"{type(exc).__name__}: {exc}"}}
        try:
            models = model_future.result()
        except (OSError, ValueError, TimeoutError):
            models = set()
    source_timestamp = clock.get("source_timestamp", source_timestamp)
    server = server_identity(state, identity_reader=identity_reader)
    # Check process identity after probes so replaced processes cannot inherit readiness.
    decisions = harness._validate_processes(processes, run_id=str(state.get("run_id", "")),
                                            identity_reader=identity_reader)
    identity_by_node = {str(row.node_id): row for row in decisions if row.node_id is not None}
    if reference is not None:
        try:
            if world_file_revision(manifest) != revision:
                raise ValueError("ground_reference_world_changed_during_probe")
        except (OSError, ValueError) as exc:
            reference = None
            ground_reference_status = f"{type(exc).__name__}:{exc}"
    if mode == "integrated" and runtime_telemetry_provider is not None:
        runtime_telemetry = runtime_telemetry_provider()
    checked_at = now_provider()
    if mode == "integrated":
        probe_rows = _runtime_telemetry_probes(manifest, runtime_telemetry, run_id=state.get("run_id"), now=checked_at)
    else:
        for probe in probe_rows.values():
            try:
                heartbeat_age = checked_at - timestamp_seconds(probe["heartbeat_timestamp"])
                position_age = checked_at - timestamp_seconds(probe["position_timestamp"])
                probe["heartbeat_fresh"] = probe.get("heartbeat_fresh") is True and -0.1 <= heartbeat_age <= HEARTBEAT_MAX_AGE_S
                probe["telemetry_fresh"] = probe.get("telemetry_fresh") is True and -0.1 <= position_age <= TELEMETRY_MAX_AGE_S
                if not probe["heartbeat_fresh"] or not probe["telemetry_fresh"]:
                    probe["reason"] = "mavlink_evidence_stale"
            except (KeyError, TypeError, ValueError):
                probe["heartbeat_fresh"] = probe["telemetry_fresh"] = False
                probe["reason"] = "mavlink_evidence_timestamp_missing"

    rows: list[dict[str, Any]] = []
    observed_system_ids: list[int] = []
    for vehicle in vehicles:
        node_id = str(vehicle["node_id"])
        expected_system_id = int(vehicle["system_id"])
        expected_component_id = int(vehicle.get("component_id", 1))
        probe = probe_rows[node_id]
        system_ids = [int(value) for value in probe.get("observed_system_ids", [])]
        component_ids = [
            int(value) for value in probe.get("observed_component_ids", [])
        ]
        observed_system_ids.extend(system_ids)
        identity = identity_by_node.get(node_id)
        process_identity_valid = bool(
            identity is not None and identity.code == harness.IDENTITY_MATCH
        )
        model_name = str(vehicle["gazebo_model_name"])
        reasons: list[str] = []
        if not process_identity_valid:
            reasons.append(identity.code if identity is not None else harness.STALE_STATE)
        if model_name not in models:
            reasons.append("gazebo_model_missing")
        if not probe.get("heartbeat_fresh"):
            reasons.append(str(probe.get("reason") or "heartbeat_stale"))
        if system_ids != [expected_system_id]:
            reasons.append("system_id_mismatch")
        if component_ids != [expected_component_id]:
            reasons.append("component_id_mismatch")
        if not probe.get("telemetry_fresh"):
            reasons.append("telemetry_stale")
        ready = not reasons
        rows.append(
            {
                "node_id": node_id,
                "system_id": expected_system_id,
                "component_id": expected_component_id,
                "endpoint": vehicle["command_endpoint"],
                "heartbeat_fresh": bool(probe.get("heartbeat_fresh")),
                "telemetry_fresh": bool(probe.get("telemetry_fresh")),
                "process_identity_valid": process_identity_valid,
                "last_seen": probe.get("last_seen"),
                "reason": "ok" if ready else ",".join(dict.fromkeys(reasons)),
                "evidence": {
                    "expected_system_id": expected_system_id,
                    "observed_system_ids": system_ids,
                    "expected_component_id": expected_component_id,
                    "observed_component_ids": component_ids,
                    "gazebo_model_name": model_name,
                    "model_present": model_name in models,
                    "process": identity.to_dict() if identity is not None else None,
                    "telemetry_source": (
                        "runtime" if mode == "integrated" else "direct_mavlink"
                    ),
                    "telemetry": probe.get("evidence", {}),
                },
                "readiness": ready,
            }
        )

    expected_models = {str(vehicle["gazebo_model_name"]) for vehicle in vehicles}
    world_correct = expected_world in worlds
    unique_system_ids = (
        len(observed_system_ids) == len(vehicles)
        and len(set(observed_system_ids)) == len(vehicles)
    )
    clock_advancing = bool(clock.get("clock_advancing"))
    ready = bool(
        world_correct
        and expected_models.issubset(models)
        and clock_advancing
        and unique_system_ids
        and all(row["readiness"] for row in rows)
        and server["process_identity_valid"]
    )
    top_reasons: list[str] = []
    if not world_correct:
        top_reasons.append("world_mismatch")
    if not expected_models.issubset(models):
        top_reasons.append("gazebo_models_missing")
    if not clock_advancing:
        top_reasons.append(str(clock.get("reason") or "gazebo_clock_stalled"))
    if not unique_system_ids:
        top_reasons.append("system_ids_not_unique")
    if any(not row["readiness"] for row in rows):
        top_reasons.append("vehicle_not_ready")
    if not server["process_identity_valid"]:
        top_reasons.append(server["reason"])
    simulator_ready = bool(world_correct and expected_models.issubset(models) and clock_advancing
                           and server["process_identity_valid"]
                           and all(row["process_identity_valid"] for row in rows))
    valid_for_ms = INTEGRATED_EVIDENCE_TTL_MS if mode == "integrated" else STANDALONE_EVIDENCE_TTL_MS
    runtime_evidence = {
        "contract_version": "1.0", "scene_id": manifest["scene_id"],
        "map_version": manifest.get("map_version", f"{manifest['scene_id']}-map-1"),
        "source_timestamp": source_timestamp, "valid_for_ms": valid_for_ms,
        "clock_advancing": clock_advancing,
        "world": {"name": expected_world, "status": "ready" if world_correct and server["process_identity_valid"] else "not_ready"},
        "models": [{"node_id": row["node_id"], "name": row["evidence"]["gazebo_model_name"],
                    "status": "ready" if row["process_identity_valid"] and row["evidence"]["model_present"] else "not_ready"}
                   for row in rows],
        "evidence_source": "simulation_integrated_health", "run_id": state.get("run_id"),
        "process_identity_valid": server["process_identity_valid"] and all(row["process_identity_valid"] for row in rows),
    }
    if not simulator_ready:
        ground_reference_status = "simulation_not_ready"
    elif reference is not None:
        runtime_evidence["ground_reference"] = reference
        runtime_evidence["world_sha256"] = reference["world_sha256"]
    evidence_fresh, evidence_reason, evidence_age = freshness(runtime_evidence, now=checked_at)
    if not evidence_fresh:
        ready = simulator_ready = False
        runtime_evidence["world"]["status"] = "unknown"
        runtime_evidence.pop("ground_reference", None)
        runtime_evidence.pop("world_sha256", None)
        ground_reference_status = "health_evidence_stale"
        top_reasons.append(evidence_reason)
    telemetry_unknown = mode == "integrated" and any(
        str(probe_rows[str(v["node_id"])].get("reason", "")).startswith("runtime_telemetry_") for v in vehicles)
    return {
        "contract_version": "1.1",
        "simulator": "gazebo",
        "mode": mode,
        "status": "ready" if ready else "not_ready",
        "ready": ready,
        "simulation_status": "ready" if simulator_ready else "not_ready",
        "system_status": "ready" if ready else "unknown" if telemetry_unknown else "not_ready",
        "source_timestamp": source_timestamp,
        "valid_for_ms": valid_for_ms,
        "runtime_evidence": runtime_evidence,
        "world_sha256": runtime_evidence.get("world_sha256"),
        "server_running": world_correct,
        "clock_advancing": clock_advancing,
        "world": expected_world,
        "models": sorted(models),
        "scene_id": manifest["scene_id"],
        "unique_system_ids": unique_system_ids,
        "checked_at": datetime.fromtimestamp(checked_at, timezone.utc).isoformat(),
        "reason": "ok" if ready else ",".join(dict.fromkeys(top_reasons)),
        "evidence": {
            "observed_worlds": worlds,
            "world_correct": world_correct,
            "expected_models": sorted(expected_models),
            "clock": clock.get("evidence", {}),
            "stability_window_s": stability_window_s,
            "run_id": state.get("run_id"),
            "gazebo_process": server,
            "evidence_age_ms": evidence_age,
            "evidence_fresh": evidence_fresh,
            "ground_reference_status": ground_reference_status,
            "telemetry_source": (
                "runtime" if mode == "integrated" else "direct_mavlink"
            ),
            "runtime_telemetry_contract_version": (
                runtime_telemetry.get("contract_version")
                if mode == "integrated" and isinstance(runtime_telemetry, dict)
                else None
            ),
        },
        "vehicles": rows,
    }
