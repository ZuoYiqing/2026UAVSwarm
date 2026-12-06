#!/usr/bin/env python3
"""Observe synchronized Gazebo model poses for one managed SITL run."""

import argparse
import hashlib
import json
import math
import os
import sys
import threading
import time
from itertools import combinations
from pathlib import Path

try:
    from .verify_sitl_safety_approval import AXES, FIXTURES, REPO_ROOT, _pinned_bytes, verify
except ImportError:
    from verify_sitl_safety_approval import AXES, FIXTURES, REPO_ROOT, _pinned_bytes, verify


TRANSPORT_ENV = ("GZ_PARTITION", "GZ_IP", "IGN_PARTITION", "IGN_IP")


def model_sample(message, expected):
    stamp = message.header.stamp
    timestamp_ns = stamp.sec * 1_000_000_000 + stamp.nsec
    if timestamp_ns <= 0:
        return None
    rows = {}
    for pose in message.pose:
        node_id = expected.get(pose.name)
        if node_id is None:
            continue
        if node_id in rows or pose.id <= 0:
            raise ValueError("duplicate_or_invalid_gazebo_model")
        p = pose.position
        if not all(math.isfinite(v) for v in (p.x, p.y, p.z)):
            raise ValueError("nonfinite_gazebo_pose")
        rows[node_id] = {"gazebo_model_id": pose.id, "gazebo_model_name": pose.name,
                         "enu_m": (p.x, p.y, p.z), "scene_ned_m": (p.y, p.x, -p.z)}
    if rows.keys() != set(expected.values()):
        return None
    if len({r["gazebo_model_id"] for r in rows.values()}) != len(rows):
        raise ValueError("duplicate_gazebo_model_id")
    distance, first, second = min(
        (math.dist(a["scene_ned_m"], b["scene_ned_m"]), left, right)
        for (left, a), (right, b) in combinations(sorted(rows.items()), 2)
    )
    return {"kind": "poses", "sim_time_ns": timestamp_ns, "vehicles": rows,
            "minimum_center_separation_m": distance, "limiting_pair": [first, second]}


def self_test():
    from gz.msgs10.pose_v_pb2 import Pose_V
    from gz.transport13 import SubscribeOptions

    expected = {f"x500_mono_cam_{i}": f"UAV-{i+1:02d}" for i in range(3)}
    packet = Pose_V()
    packet.header.stamp.sec = 3
    packet.header.stamp.nsec = 40
    assert model_sample(packet, expected) is None
    for i, (name, east) in enumerate(zip(expected, (0., 8., -8.)), 20):
        pose = packet.pose.add(name=name, id=i)
        pose.position.x, pose.position.y, pose.position.z = east, 2., 1.
    row = model_sample(packet, expected)
    assert row["sim_time_ns"] == 3_000_000_040
    assert row["vehicles"]["UAV-02"]["scene_ned_m"] == (2., 8., -1.)
    assert row["minimum_center_separation_m"] == 8.
    packet.pose[2].id = packet.pose[1].id
    try:
        model_sample(packet, expected)
    except ValueError as exc:
        assert str(exc) == "duplicate_gazebo_model_id"
    else:
        raise AssertionError("duplicate model IDs must fail")
    options = SubscribeOptions()
    options.msgs_per_sec = 10
    assert options.msgs_per_sec == 10 and options.throttled is True
    print("PASS offline protobuf, ENU/NED, distance, model identity and subscription options")


def read_bound_state(path, read_state, expected_run=None):
    state = read_state(path)
    if state is None:
        raise ValueError(f"harness_state_not_found:{path}; runtime-root must contain harness_state.json")
    run_id = state.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError(f"managed_run_id_missing:{path}")
    if expected_run is not None and expected_run != run_id:
        raise ValueError(f"managed_run_id_mismatch:expected={expected_run},observed={run_id}")
    return state


def transport_environment(processes, *, proc_root=Path("/proc")):
    environments = []
    for process in processes:
        entries = (proc_root / str(process["pid"]) / "environ").read_bytes().split(b"\0")
        environments.append({
            key: os.fsdecode(entry.split(b"=", 1)[1])
            for key in TRANSPORT_ENV
            for entry in entries
            if entry.startswith(key.encode() + b"=")
        })
    if not environments or any(environment != environments[0] for environment in environments):
        raise ValueError("managed_gazebo_transport_environment_ambiguous")
    return environments[0]


def record(args):
    repo = args.repo.resolve(strict=True)
    sys.path.insert(0, str(repo))
    from simulation.px4_gazebo import gazebo_evidence, harness

    runtime_root = (args.runtime_root or harness.resolve_runtime_root(repo)).resolve()
    state_path = runtime_root / harness.STATE_FILENAME
    state = read_bound_state(state_path, harness.read_state, args.run_id)
    run_id = state["run_id"]
    approved_bytes = verify(repo, revision=args.approval_revision, uav01_round2=args.uav01_round2,
                            three_serial_policy=args.three_serial_policy)
    approval = json.loads(approved_bytes)
    review_info = approval["validation"]
    raw = _pinned_bytes(repo / FIXTURES / review_info["geometry_review_path"], review_info["geometry_review_sha256"])
    review = json.loads(raw)
    config = "simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json"
    expected = review["environment"]["expected_vehicle_identities"]
    max_pose_gap_s = approval["live_conditions"]["max_pose_wall_time_gap_s"]
    pads = {route["node_id"]: tuple(route["launch_position_m"][axis] for axis in AXES)
            for route in approval["routes"]}

    binding = {
        "manifest_path": str((repo / config).resolve()), "world_name": review["world_name"],
        "world_sha256": review["world_sha256"], "world_sha256_scheme": review["world_sha256_scheme"],
        "px4_commit": review["environment"]["px4_commit"], "gazebo_version": review["environment"]["gazebo_sim_version"],
    }

    def verify_run():
        current = read_bound_state(state_path, harness.read_state, run_id)
        for field, value in binding.items():
            if current.get(field) != value:
                raise ValueError(f"managed_run_binding_mismatch:{field}:expected={value},observed={current.get(field)}")
        processes = current["processes"]
        if (len(processes) != len(expected) or {p["node_id"] for p in processes} != set(expected)
                or processes != state["processes"]
                or any(harness.validate_process_identity(p, run_id=run_id).code != harness.IDENTITY_MATCH
                       for p in processes)):
            raise ValueError("managed_px4_identity_invalid")
        if (current.get("gazebo_processes") != state.get("gazebo_processes")
                or not gazebo_evidence.server_identity(current)["process_identity_valid"]):
            raise ValueError("managed_gazebo_identity_invalid")

    verify_run()
    transport = transport_environment(state["gazebo_processes"])
    verify_run()
    for key in TRANSPORT_ENV:
        if key in transport:
            os.environ[key] = transport[key]
        else:
            os.environ.pop(key, None)
    from gz.msgs10.pose_v_pb2 import Pose_V
    from gz.transport13 import Node, SubscribeOptions

    model_root = Path(state["px4_dir"]) / "Tools/simulation/gz/models"
    for model, expected_hash in review["environment"]["installed_model_sdf_hashes_sha256"].items():
        _pinned_bytes(model_root / model / "model.sdf", expected_hash, checkout=False)
    names = {row["gazebo_model_name"]: key for key, row in expected.items()}
    topic = f'/world/{review["world_name"]}/dynamic_pose/info'
    lock = threading.Lock()
    options = SubscribeOptions()
    options.msgs_per_sec = 10
    counts = {"samples": 0, "incomplete": 0, "duplicates": 0}
    last_ns = last_receive = model_ids = minimum = problem = None
    max_gap = 0.
    accepting = True

    with args.output.open("x", encoding="utf-8", newline="\n", buffering=1) as output:
        def emit(row):
            output.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")

        def receive(message):
            nonlocal last_ns, last_receive, model_ids, minimum, problem, max_gap
            wall, monotonic = time.time_ns(), time.monotonic()
            with lock:
                if not accepting or problem:
                    return
                try:
                    row = model_sample(message, names)
                    if row is None:
                        counts["incomplete"] += 1
                        return
                    now_ns = row["sim_time_ns"]
                    if now_ns == last_ns:
                        counts["duplicates"] += 1
                        return
                    if last_ns is not None and now_ns < last_ns:
                        raise ValueError("gazebo_pose_clock_regressed")
                    ids = {key: p["gazebo_model_id"] for key, p in row["vehicles"].items()}
                    if model_ids is not None and ids != model_ids:
                        raise ValueError("gazebo_model_identity_changed")
                    if last_receive is not None:
                        max_gap = max(max_gap, monotonic - last_receive)
                    last_ns, last_receive, model_ids = now_ns, monotonic, ids
                    distance = row["minimum_center_separation_m"]
                    minimum = distance if minimum is None else min(minimum, distance)
                    counts["samples"] += 1
                    for node_id, vehicle in row["vehicles"].items():
                        vehicle["pad_center_error_3d_m"] = math.dist(vehicle["scene_ned_m"], pads[node_id])
                    emit({**row, "receive_unix_ns": wall})
                except (ValueError, OSError) as exc:
                    problem = str(exc)

        emit({"kind": "capture_start", "scope": "gazebo_model_poses_only", "run_id": run_id,
              "scene_id": review["scene_id"], "map_version": review["map_version"], "world_sha256": review["world_sha256"],
              "review_sha256": hashlib.sha256(raw).hexdigest(),
              "simulation_approval_sha256": hashlib.sha256(approved_bytes).hexdigest(),
              "safety_evidence_id": approval["evidence_id"],
              "harness_state_path": str(state_path), "gazebo_transport": transport,
              "gazebo_server_pids": [row["pid"] for row in state["gazebo_processes"]],
              "topic": topic, "gazebo_version": state["gazebo_version"],
              "px4_commit": state["px4_commit"], "receive_unix_ns": time.time_ns()})
        node = None
        started = next_check = time.monotonic()
        try:
            node = Node()
            node.subscribe(Pose_V, topic, receive, options)
            if topic not in node.subscribed_topics():
                raise ValueError("gazebo_subscription_failed")
            while time.monotonic() - started < args.duration:
                now = time.monotonic()
                with lock:
                    if problem:
                        raise ValueError(problem)
                    if last_receive is None and now - started > 8:
                        raise ValueError("gazebo_pose_initial_timeout")
                    if last_receive is not None and now - last_receive > max_pose_gap_s:
                        raise ValueError("gazebo_pose_wall_time_gap")
                if now >= next_check:
                    verify_run()
                    next_check = now + 2
                time.sleep(.1)
            verify_run()
        except (OSError, RuntimeError, ValueError, KeyError, KeyboardInterrupt) as exc:
            problem = f"{type(exc).__name__}:{exc}"
        finally:
            with lock:
                accepting = False
            if node is not None:
                node.unsubscribe(topic)
        if (counts["samples"] < 3 or max_gap > max_pose_gap_s
                or counts["incomplete"] > (counts["samples"] + counts["incomplete"]) * .1):
            problem = problem or "insufficient_simultaneous_pose_coverage"
        summary = {"kind": "capture_end", "status": "recorded" if problem is None else "invalid_capture",
                   "run_id": run_id, "reason": problem, **counts, "max_wall_gap_s": max_gap,
                   "minimum_observed_center_separation_m": minimum, "receive_unix_ns": time.time_ns()}
        emit(summary)
    print(json.dumps(summary))
    return 0 if problem is None else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--runtime-root", type=Path, help="directory containing harness_state.json; defaults to the harness resolver")
    parser.add_argument("--run-id", help="optional assertion against the run_id in harness_state.json")
    release = parser.add_mutually_exclusive_group()
    release.add_argument("--approval-revision", type=int, choices=(1, 2), default=2)
    release.add_argument("--uav01-round2", action="store_true", help="bind evidence to the separate UAV-01 trial approval")
    release.add_argument("--three-serial-policy", action="store_true", help="bind evidence to the derived serial trial")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--duration", type=float, default=300)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.output is None or not 5 <= args.duration <= 1200:
        parser.error("output and duration in [5,1200] are required")
    try:
        return record(args)
    except (ImportError, KeyError, OSError, RuntimeError, ValueError) as exc:
        print(f"observe_sitl_gazebo_poses: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
