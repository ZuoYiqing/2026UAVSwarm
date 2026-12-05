#!/usr/bin/env python3
"""Manifest-driven PX4/Gazebo multi-instance harness.

The module contains only simulation process and binding logic. It does not
authorize Runtime actions or replace PX4's flight-control implementation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


HARNESS_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_DIR.parent.parent
DEFAULT_MANIFEST_PATH = HARNESS_DIR / "config" / "three_uav_sitl.json"
DEFAULT_RUNTIME_DIR = Path(".runtime") / "px4_gazebo"
STATE_FILENAME = "harness_state.json"


def resolve_runtime_root(repo_root: Path) -> Path:
    """Resolve the same simulation state root for start, stop and preflight."""
    configured = os.environ.get("UAV_SIM_RUNTIME_ROOT")
    root = Path(os.path.expandvars(configured)).expanduser() if configured else DEFAULT_RUNTIME_DIR
    return root if root.is_absolute() else repo_root / root


RUNTIME_ROOT = resolve_runtime_root(REPO_ROOT)
STATE_PATH = RUNTIME_ROOT / STATE_FILENAME
MINIMUM_VEHICLE_COUNT = 3
HARNESS_RUN_ID_ENV = "UAV_SWARM_HARNESS_RUN_ID"
WORLD_SHA256_SCHEME = "sha256-lf-v1"
RUNTIME_LISTENER_SUFFIX = " runtime listener"
PX4_UDP_BIND_HOST = "0.0.0.0"
PX4_UDP_LOCAL_PORTS = (
    (14580, "offboard local"),
    (18570, "GCS local"),
    (14280, "payload local"),
    (13030, "gimbal local"),
)
PX4_UDP_LOCAL_SUFFIXES = tuple(f" {role}" for _, role in PX4_UDP_LOCAL_PORTS)
PROC_EMPTY_CMDLINE_RECHECKS = 4
PROC_EMPTY_CMDLINE_RECHECK_S = 0.025


def canonical_world_bytes(contents: bytes) -> bytes:
    """Normalize only Git's LF/CRLF checkout variation for world identity."""
    normalized = contents.replace(b"\r\n", b"\n")
    if b"\r" in normalized:
        raise ValueError("world_line_endings_unsupported")
    return normalized

IDENTITY_OBSERVED = "identity_observed"
IDENTITY_MATCH = "match"
PROCESS_EXITED = "process_exited"
STALE_STATE = "stale_state"
PROCESS_IDENTITY_MISMATCH = "process_identity_mismatch"
SIGTERM = int(getattr(signal, "SIGTERM", 15))
SIGKILL = int(getattr(signal, "SIGKILL", 9))


class HarnessError(RuntimeError):
    """Raised when the harness cannot start or its configuration is unsafe."""


@dataclass(frozen=True, slots=True)
class GazeboPose:
    x_m: float
    y_m: float
    z_m: float
    roll_rad: float
    pitch_rad: float
    yaw_rad: float

    def px4_env_value(self) -> str:
        return ",".join(
            f"{value:.6f}"
            for value in (
                self.x_m,
                self.y_m,
                self.z_m,
                self.roll_rad,
                self.pitch_rad,
                self.yaw_rad,
            )
        )


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """Linux process identity captured from procfs for one harness run."""

    pid: int
    pgid: int
    proc_start_time_ticks: int
    executable: str
    cmdline: tuple[str, ...]
    cwd: str
    run_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "pgid": self.pgid,
            "proc_start_time_ticks": self.proc_start_time_ticks,
            "executable": self.executable,
            "cmdline": list(self.cmdline),
            "cwd": self.cwd,
            "run_id": self.run_id,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ProcessIdentity:
        cmdline = value.get("cmdline")
        if not isinstance(cmdline, list) or not cmdline:
            raise ValueError("cmdline must be a non-empty list")
        run_id = value.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be a non-empty string")
        return cls(
            pid=int(value["pid"]),
            pgid=int(value["pgid"]),
            proc_start_time_ticks=int(value["proc_start_time_ticks"]),
            executable=str(value["executable"]),
            cmdline=tuple(str(part) for part in cmdline),
            cwd=str(value["cwd"]),
            run_id=run_id,
        )


@dataclass(frozen=True, slots=True)
class ProcessIdentityReadResult:
    code: str
    identity: ProcessIdentity | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class ProcessIdentityDecision:
    code: str
    node_id: str | None
    pid: int | None
    signal_allowed: bool
    mismatches: tuple[str, ...] = ()
    expected: ProcessIdentity | None = None
    observed: ProcessIdentity | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "node_id": self.node_id,
            "pid": self.pid,
            "signal_allowed": self.signal_allowed,
            "mismatches": list(self.mismatches),
            "expected": self.expected.to_dict() if self.expected else None,
            "observed": self.observed.to_dict() if self.observed else None,
            "detail": self.detail,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise HarnessError(f"JSON root must be an object: {path}")
    return value


def resolve_repo_path(value: str) -> Path:
    path = Path(os.path.expandvars(os.path.expanduser(value)))
    return path if path.is_absolute() else REPO_ROOT / path


def resolve_vehicle_runtime_dir(value: str) -> Path:
    path = resolve_repo_path(value)
    if path.is_relative_to(REPO_ROOT / DEFAULT_RUNTIME_DIR):
        path = RUNTIME_ROOT / path.relative_to(REPO_ROOT / DEFAULT_RUNTIME_DIR)
    root = RUNTIME_ROOT.resolve()
    resolved = path.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise HarnessError(f"vehicle runtime directory outside the simulation runtime root: {path}")
    return resolved


def resolve_px4_dir(manifest: dict[str, Any]) -> Path:
    configured = os.environ.get(
        "PX4_AUTOPILOT_DIR",
        str(manifest.get("px4_autopilot_dir", "~/PX4-Autopilot")),
    )
    return Path(os.path.expandvars(os.path.expanduser(configured))).resolve()


def normalize_angle_rad(value: float) -> float:
    return (float(value) + math.pi) % (2.0 * math.pi) - math.pi


def ned_to_gazebo_pose(spawn_ned: dict[str, Any]) -> GazeboPose:
    """Convert local NED position/yaw to Gazebo ENU/Z-up."""
    yaw_ned_rad = math.radians(float(spawn_ned.get("yaw_deg", 0.0)))
    return GazeboPose(
        x_m=float(spawn_ned["y_m"]),
        y_m=float(spawn_ned["x_m"]),
        z_m=-float(spawn_ned["z_m"]),
        roll_rad=0.0,
        pitch_rad=0.0,
        yaw_rad=normalize_angle_rad((math.pi / 2.0) - yaw_ned_rad),
    )


def parse_udpin_endpoint(endpoint: str) -> tuple[str, int]:
    prefix = "udpin:"
    if not endpoint.startswith(prefix):
        raise HarnessError(f"endpoint must use udpin: syntax: {endpoint}")
    host_port = endpoint[len(prefix) :]
    try:
        host, raw_port = host_port.rsplit(":", 1)
        port = int(raw_port)
    except (ValueError, TypeError) as exc:
        raise HarnessError(f"invalid endpoint: {endpoint}") from exc
    if not host or not 1 <= port <= 65535:
        raise HarnessError(f"invalid endpoint: {endpoint}")
    return host, port


def validate_manifest(
    manifest: dict[str, Any],
    *,
    scene: dict[str, Any] | None = None,
) -> None:
    required = {
        "version",
        "px4_autopilot_dir",
        "build_target",
        "scene_id",
        "scene_path",
        "world_name",
        "world_path",
        "airframe_autostart",
        "px4_sim_model",
        "origin",
        "vehicles",
    }
    missing = sorted(required - manifest.keys())
    if missing:
        raise HarnessError(f"manifest missing fields: {', '.join(missing)}")
    vehicles = manifest["vehicles"]
    if not isinstance(vehicles, list) or len(vehicles) < MINIMUM_VEHICLE_COUNT:
        raise HarnessError(f"manifest must define at least {MINIMUM_VEHICLE_COUNT} vehicles")

    unique_fields = (
        "node_id",
        "px4_instance",
        "system_id",
        "gazebo_model_name",
        "command_endpoint",
        "px4_mavlink_local_port",
        "gcs_local_port",
        "runtime_dir",
    )
    for field in unique_fields:
        values = [vehicle.get(field) for vehicle in vehicles]
        if any(value is None or value == "" for value in values):
            raise HarnessError(f"vehicle field is required: {field}")
        if len(set(values)) != len(values):
            raise HarnessError(f"vehicle field must be unique: {field}")

    for vehicle in vehicles:
        instance = int(vehicle["px4_instance"])
        system_id = int(vehicle["system_id"])
        component_id = int(vehicle.get("component_id", 1))
        expected_model = f"{str(manifest['px4_sim_model']).removeprefix('gz_')}_{instance}"
        if system_id != instance + 1:
            raise HarnessError(
                f"{vehicle['node_id']} system_id must equal px4_instance + 1 "
                f"for this PX4 build"
            )
        if not 1 <= component_id <= 255:
            raise HarnessError(
                f"{vehicle['node_id']} component_id must be between 1 and 255"
            )
        if vehicle["gazebo_model_name"] != expected_model:
            raise HarnessError(
                f"{vehicle['node_id']} expected Gazebo model {expected_model}"
            )
        if vehicle.get("command_endpoint") != vehicle.get("telemetry_endpoint"):
            raise HarnessError(
                f"{vehicle['node_id']} command and telemetry endpoints must share "
                "the PX4 offboard link in v0.1"
            )
        _, endpoint_port = parse_udpin_endpoint(str(vehicle["command_endpoint"]))
        expected_remote_port = 14540 + instance if instance <= 9 else 14549
        if endpoint_port != expected_remote_port:
            raise HarnessError(
                f"{vehicle['node_id']} endpoint port must be {expected_remote_port}"
            )
        if int(vehicle["px4_mavlink_local_port"]) != 14580 + instance:
            raise HarnessError(
                f"{vehicle['node_id']} px4_mavlink_local_port does not match PX4 rule"
            )
        if int(vehicle["gcs_local_port"]) != 18570 + instance:
            raise HarnessError(
                f"{vehicle['node_id']} gcs_local_port does not match PX4 rule"
            )
        ned_to_gazebo_pose(vehicle["spawn_ned"])

    if scene is not None:
        validate_scene_binding(manifest, scene)


def validate_scene_binding(
    manifest: dict[str, Any],
    scene: dict[str, Any],
) -> None:
    if manifest["scene_id"] != scene.get("scene_id"):
        raise HarnessError("manifest scene_id does not match scene.json")
    if scene.get("frame") != "local_ned":
        raise HarnessError("three-UAV harness requires scene frame local_ned")
    if manifest.get("origin") != scene.get("origin"):
        raise HarnessError("manifest origin does not match scene.json origin")

    scene_vehicles = {
        str(vehicle["node_id"]): vehicle for vehicle in scene.get("vehicles", [])
    }
    manifest_vehicles = {
        str(vehicle["node_id"]): vehicle for vehicle in manifest["vehicles"]
    }
    if set(scene_vehicles) != set(manifest_vehicles):
        raise HarnessError("manifest and scene.json vehicle IDs differ")
    for node_id, binding in manifest_vehicles.items():
        if scene_vehicles[node_id].get("initial_pose") != binding.get("spawn_ned"):
            raise HarnessError(f"{node_id} spawn differs between manifest and scene.json")


def load_manifest(path: Path = DEFAULT_MANIFEST_PATH) -> dict[str, Any]:
    manifest = load_json(path.resolve())
    scene = load_json(resolve_repo_path(str(manifest["scene_path"])))
    validate_manifest(manifest, scene=scene)
    runtime_config_path = REPO_ROOT / "config" / "vehicles.sitl.json"
    if path.resolve() == DEFAULT_MANIFEST_PATH.resolve() and runtime_config_path.exists():
        validate_runtime_mapping(manifest, load_json(runtime_config_path))
    return manifest


def runtime_mapping_rows(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate the compatibility Runtime mapping from the manifest truth."""
    return [
        {
            "node_id": row["node_id"],
            "endpoint": row["command_endpoint"],
            "telemetry_endpoint": row["telemetry_endpoint"],
            "system_id": int(row["system_id"]),
            "component_id": int(row.get("component_id", 1)),
            "enabled": bool(row.get("enabled", True)),
        }
        for row in manifest["vehicles"]
    ]


def validate_runtime_mapping(
    manifest: dict[str, Any], runtime_config: dict[str, Any]
) -> None:
    """Reject drift in the retained generated compatibility JSON."""
    expected = runtime_mapping_rows(manifest)
    actual = [
        {
            key: row.get(key)
            for key in (
                "node_id",
                "endpoint",
                "telemetry_endpoint",
                "system_id",
                "component_id",
                "enabled",
            )
        }
        for row in runtime_config.get("vehicles", [])
    ]
    if runtime_config.get("scene_id") != manifest.get("scene_id") or actual != expected:
        raise HarnessError(
            "shared_config_mismatch:"
            + json.dumps(
                {
                    "authoritative_source": str(DEFAULT_MANIFEST_PATH),
                    "read_only_shared_config": str(
                        REPO_ROOT / "config" / "vehicles.sitl.json"
                    ),
                    "expected_scene_id": manifest.get("scene_id"),
                    "actual_scene_id": runtime_config.get("scene_id"),
                    "expected_vehicles": expected,
                    "actual_vehicles": actual,
                },
                sort_keys=True,
            )
        )


def mapping_rows(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for vehicle in manifest["vehicles"]:
        gazebo_pose = ned_to_gazebo_pose(vehicle["spawn_ned"])
        rows.append(
            {
                "node_id": vehicle["node_id"],
                "px4_instance": int(vehicle["px4_instance"]),
                "system_id": int(vehicle["system_id"]),
                "gazebo_model_name": vehicle["gazebo_model_name"],
                "command_endpoint": vehicle["command_endpoint"],
                "telemetry_endpoint": vehicle["telemetry_endpoint"],
                "spawn_ned": vehicle["spawn_ned"],
                "spawn_gazebo": {
                    "x_m": gazebo_pose.x_m,
                    "y_m": gazebo_pose.y_m,
                    "z_m": gazebo_pose.z_m,
                    "yaw_rad": gazebo_pose.yaw_rad,
                },
                "runtime_dir": vehicle["runtime_dir"],
            }
        )
    return rows


def print_mapping_table(manifest: dict[str, Any]) -> None:
    header = (
        "node_id  instance  sysid  gazebo_model  endpoint                    "
        "spawn NED (m)      runtime_dir"
    )
    print(header)
    print("-" * len(header))
    for row in mapping_rows(manifest):
        spawn = row["spawn_ned"]
        spawn_text = f"({spawn['x_m']},{spawn['y_m']},{spawn['z_m']})"
        print(
            f"{row['node_id']:<8} "
            f"{row['px4_instance']:<9} "
            f"{row['system_id']:<6} "
            f"{row['gazebo_model_name']:<13} "
            f"{row['command_endpoint']:<27} "
            f"{spawn_text:<18} "
            f"{row['runtime_dir']}"
        )


def udp_port_available(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((host, port))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def required_udp_ports(manifest: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Only ports bound by the PX4 processes of this harness run."""
    # Match PX4's IPv4 INADDR_ANY bind, not the offboard destination address.
    return [
        (PX4_UDP_BIND_HOST, base + int(vehicle["px4_instance"]), f"{vehicle['node_id']} {role}")
        for vehicle in manifest["vehicles"]
        for base, role in PX4_UDP_LOCAL_PORTS
    ]


def runtime_listener_udp_ports(manifest: dict[str, Any]) -> list[tuple[str, int, str]]:
    """PX4 send destinations owned by Runtime; never probed as free binds."""
    return [
        (*parse_udpin_endpoint(str(vehicle["command_endpoint"])),
         f"{vehicle['node_id']}{RUNTIME_LISTENER_SUFFIX}")
        for vehicle in manifest["vehicles"]
    ]


def process_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ProcessLookupError, ValueError):
        return False
    return True


def _read_optional_state(path: Path) -> dict[str, Any] | None:
    try:
        return load_json(path)
    except FileNotFoundError:
        return None


def read_state(path: Path | None = None) -> dict[str, Any] | None:
    path = STATE_PATH if path is None else path
    try:
        return _read_optional_state(path)
    except (OSError, UnicodeError, json.JSONDecodeError, HarnessError) as exc:
        raise HarnessError(
            f"{STALE_STATE}: invalid harness state at {path}: {exc}"
        ) from exc


def gazebo_models() -> set[str]:
    try:
        result = subprocess.run(
            ["gz", "model", "--list"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {
        line.strip().lstrip("-").strip()
        for line in result.stdout.splitlines()
        if line.strip().startswith("- ")
    }


def wait_for_model(model_name: str, process: subprocess.Popen[Any], timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise HarnessError(
                f"PX4 exited before Gazebo model {model_name} became ready "
                f"(exit={process.returncode})"
            )
        if model_name in gazebo_models():
            return
        time.sleep(1.0)
    raise HarnessError(f"timed out waiting for Gazebo model {model_name}")


def command_output(command: list[str]) -> str:
    result = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout.strip()


def _foreign_px4_pids() -> list[int]:
    result = subprocess.run(
        ["pgrep", "-x", "px4"],
        check=False,
        capture_output=True,
        text=True,
    )
    return [int(line) for line in result.stdout.splitlines() if line.strip().isdigit()]


def _running_gazebo_worlds() -> list[str]:
    try:
        result = subprocess.run(
            ["gz", "topic", "-l"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    worlds = []
    for line in result.stdout.splitlines():
        if line.startswith("/world/") and line.endswith("/clock"):
            worlds.append(line.removeprefix("/world/").removesuffix("/clock"))
    return sorted(set(worlds))


def _validate_start_state(
    current_state: dict[str, Any] | None,
    *,
    manifest: dict[str, Any],
    manifest_path: Path,
    headless: bool,
) -> bool:
    """Return True only for the same complete, live, managed launch."""
    if not current_state:
        return False
    processes = list(current_state.get("processes", []))
    identities = _validate_processes(
        processes,
        run_id=str(current_state.get("run_id", "")),
    )
    unsafe = [
        row
        for row in identities
        if row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
    ]
    if unsafe:
        raise HarnessError(
            f"{unsafe[0].code}: "
            + json.dumps([row.to_dict() for row in unsafe], sort_keys=True)
        )
    if all(row.code == PROCESS_EXITED for row in identities):
        cleanup = _wait_for_cleanup(current_state, timeout_s=0)
        if not cleanup["clean"]:
            raise HarnessError("cleanup_incomplete:" + json.dumps(cleanup, sort_keys=True))
        _cleanup_harness_state(processes)
        return False
    if any(row.code != IDENTITY_MATCH for row in identities):
        raise HarnessError("managed_run_incomplete: stop the existing run before restarting")
    requested_nodes = {row["node_id"] for row in manifest["vehicles"]}
    if {row.node_id for row in identities} != requested_nodes:
        raise HarnessError("managed_run_incomplete: running vehicle set differs")

    world_path = resolve_repo_path(str(manifest["world_path"])).resolve()
    if (current_state.get("manifest_path") != str(manifest_path.resolve())
            or current_state.get("manifest_sha256") != _manifest_digest(manifest)
            or current_state.get("px4_dir") != str(resolve_px4_dir(manifest))
            or current_state.get("mode") != ("headless" if headless else "gui")
            or current_state.get("world_name") != manifest["world_name"]
            or current_state.get("world_path") != str(world_path)
            or not world_path.is_file()
            or current_state.get("world_file_sha256") != hashlib.sha256(world_path.read_bytes()).hexdigest()):
        raise HarnessError("running_configuration_mismatch: stop the existing run before changing configuration")

    try:
        from .gazebo_evidence import server_identity
    except ImportError:
        from gazebo_evidence import server_identity
    if not server_identity(current_state)["process_identity_valid"]:
        raise HarnessError("gazebo_process_identity_invalid: stop the existing run before restarting")
    if _running_gazebo_worlds() != [manifest["world_name"]]:
        raise HarnessError("gazebo_world_unavailable_or_conflicting: expected " + manifest["world_name"])
    missing = {str(row["gazebo_model_name"]) for row in manifest["vehicles"]} - gazebo_models()
    if missing:
        raise HarnessError("gazebo_models_missing: " + ", ".join(sorted(missing)))
    return True


def _manifest_digest(manifest: dict[str, Any]) -> str:
    contents = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(contents).hexdigest()


def preflight(manifest: dict[str, Any]) -> dict[str, Any]:
    if os.name != "posix":
        raise HarnessError("PX4/Gazebo multi-vehicle harness must run inside Linux/WSL")

    px4_dir = resolve_px4_dir(manifest)
    build_dir = px4_dir / "build" / str(manifest["build_target"])
    binary = build_dir / "bin" / "px4"
    etc_dir = build_dir / "etc"
    world_path = resolve_repo_path(str(manifest["world_path"]))
    if not px4_dir.is_dir():
        raise HarnessError(f"PX4_AUTOPILOT_DIR not found: {px4_dir}")
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise HarnessError(
            f"PX4 SITL binary missing: {binary}; run 'make px4_sitl' first"
        )
    if not etc_dir.is_dir():
        raise HarnessError(f"PX4 etc directory missing: {etc_dir}")
    if not world_path.is_file():
        raise HarnessError(f"Gazebo world missing: {world_path}")

    model = str(manifest["px4_sim_model"]).removeprefix("gz_")
    model_path = px4_dir / "Tools" / "simulation" / "gz" / "models" / model / "model.sdf"
    if not model_path.is_file():
        raise HarnessError(f"Gazebo model missing: {model_path}")
    foreign_px4 = _foreign_px4_pids()
    if foreign_px4:
        raise HarnessError(
            "other PX4 processes are running; stop them explicitly before starting "
            f"the harness: {foreign_px4}"
        )
    worlds = _running_gazebo_worlds()
    if worlds:
        raise HarnessError(
            "another Gazebo world is running; stop it explicitly before starting "
            f"the harness: {worlds}"
        )

    occupied = [
        f"{label} {host}:{port}"
        for host, port, label in required_udp_ports(manifest)
        if not udp_port_available(host, port)
    ]
    if occupied:
        raise HarnessError("UDP ports are already occupied: " + ", ".join(occupied))

    try:
        px4_commit = command_output(["git", "-C", str(px4_dir), "rev-parse", "HEAD"])
        gazebo_version = command_output(["gz", "sim", "--versions"]).splitlines()[0]
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise HarnessError(f"failed to inspect PX4/Gazebo environment: {exc}") from exc
    return {
        "px4_dir": px4_dir,
        "build_dir": build_dir,
        "binary": binary,
        "etc_dir": etc_dir,
        "world_path": world_path,
        "px4_commit": px4_commit,
        "gazebo_version": gazebo_version,
    }


def px4_environment(
    manifest: dict[str, Any],
    vehicle: dict[str, Any],
    *,
    environment: dict[str, Any],
    headless: bool,
    standalone: bool,
) -> dict[str, str]:
    px4_dir = Path(environment["px4_dir"])
    build_dir = Path(environment["build_dir"])
    world_path = Path(environment["world_path"])
    origin = manifest["origin"]
    gazebo_pose = ned_to_gazebo_pose(vehicle["spawn_ned"])
    env = os.environ.copy()
    env.update(
        {
            "PX4_SYS_AUTOSTART": str(manifest["airframe_autostart"]),
            "PX4_SIM_MODEL": str(manifest["px4_sim_model"]),
            "PX4_GZ_MODEL_POSE": gazebo_pose.px4_env_value(),
            "PX4_GZ_WORLD": str(manifest["world_name"]),
            "PX4_HOME_LAT": str(origin["lat_deg"]),
            "PX4_HOME_LON": str(origin["lon_deg"]),
            "PX4_HOME_ALT": str(origin["alt_m"]),
            "PX4_GZ_MODELS": str(px4_dir / "Tools" / "simulation" / "gz" / "models"),
            "PX4_GZ_WORLDS": str(world_path.parent),
            "PX4_GZ_PLUGINS": str(
                build_dir / "src" / "modules" / "simulation" / "gz_plugins"
            ),
            "PX4_GZ_SERVER_CONFIG": str(
                px4_dir / "src" / "modules" / "simulation" / "gz_bridge" / "server.config"
            ),
            "GZ_SIM_SERVER_CONFIG_PATH": str(
                px4_dir / "src" / "modules" / "simulation" / "gz_bridge" / "server.config"
            ),
            "GZ_IP": "127.0.0.1",
        }
    )
    resource_paths = [
        env["PX4_GZ_MODELS"],
        str(world_path.parent),
        os.environ.get("GZ_SIM_RESOURCE_PATH", ""),
    ]
    plugin_paths = [
        env["PX4_GZ_PLUGINS"],
        os.environ.get("GZ_SIM_SYSTEM_PLUGIN_PATH", ""),
    ]
    env["GZ_SIM_RESOURCE_PATH"] = ":".join(path for path in resource_paths if path)
    env["GZ_SIM_SYSTEM_PLUGIN_PATH"] = ":".join(
        path for path in plugin_paths if path
    )
    if standalone:
        env["PX4_GZ_STANDALONE"] = "1"
    else:
        env.pop("PX4_GZ_STANDALONE", None)
    if headless:
        env["HEADLESS"] = "1"
    else:
        env.pop("HEADLESS", None)
    return env


def _write_state(state: dict[str, Any]) -> None:
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temporary.replace(STATE_PATH)


def _parse_proc_start_time(stat_text: str) -> int:
    """Return proc stat field 22 without splitting the parenthesized comm field."""
    comm_end = stat_text.rfind(") ")
    if comm_end < 0:
        raise ValueError("missing proc stat comm terminator")
    # The tail starts at field 3 (state), so field 22 is tail index 19.
    tail = stat_text[comm_end + 2 :].split()
    if len(tail) <= 19:
        raise ValueError("proc stat does not contain field 22")
    return int(tail[19])


def _proc_run_id(environ: bytes) -> str:
    prefix = f"{HARNESS_RUN_ID_ENV}=".encode("utf-8")
    for entry in environ.split(b"\0"):
        if entry.startswith(prefix):
            return entry[len(prefix) :].decode("utf-8", errors="strict")
    return ""


def read_process_identity(
    pid: int, *, proc_root: Path = Path("/proc"), sleep: Callable[[float], None] = time.sleep,
) -> ProcessIdentityReadResult:
    """Read one coherent identity snapshot from Linux procfs."""
    process_root = proc_root / str(pid)
    first_start_time = None
    try:
        first_stat = (process_root / "stat").read_text(encoding="utf-8")
        first_start_time = _parse_proc_start_time(first_stat)
        if first_stat[first_stat.rfind(")") + 2:].split()[0] in {"Z", "X"}:
            return ProcessIdentityReadResult(code=PROCESS_EXITED, detail="process_is_zombie_or_dead")
        for attempt in range(PROC_EMPTY_CMDLINE_RECHECKS + 1):
            if attempt:
                sleep(PROC_EMPTY_CMDLINE_RECHECK_S)
                stat = (process_root / "stat").read_text(encoding="utf-8")
                if _parse_proc_start_time(stat) != first_start_time:
                    return ProcessIdentityReadResult(code=STALE_STATE, detail="process_changed_while_reading_procfs")
                if stat[stat.rfind(")") + 2:].split()[0] in {"Z", "X"}:
                    return ProcessIdentityReadResult(code=PROCESS_EXITED, detail="process_exited_during_read")
            cmdline = tuple(
                part.decode("utf-8", errors="surrogateescape")
                for part in (process_root / "cmdline").read_bytes().split(b"\0")
                if part
            )
            if cmdline:
                break
        else:
            raise ValueError("process cmdline is empty after bounded recheck")
        executable = os.readlink(process_root / "exe")
        cwd = os.readlink(process_root / "cwd")
        run_id = _proc_run_id((process_root / "environ").read_bytes())
        pgid = os.getpgid(pid)
        second_start_time = _parse_proc_start_time(
            (process_root / "stat").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ProcessLookupError) as exc:
        # A missing individual procfs entry need not mean the PID has exited.
        try:
            current_stat = (process_root / "stat").read_text(encoding="utf-8")
            current_start_time = _parse_proc_start_time(current_stat)
        except (FileNotFoundError, ProcessLookupError):
            return ProcessIdentityReadResult(code=PROCESS_EXITED)
        except (OSError, UnicodeError, ValueError) as stat_error:
            return ProcessIdentityReadResult(code=STALE_STATE, detail=f"proc_stat_unavailable:{stat_error}")
        if first_start_time is not None and first_start_time != current_start_time:
            return ProcessIdentityReadResult(code=STALE_STATE, detail="process_changed_while_reading_procfs")
        if current_stat[current_stat.rfind(")") + 2:].split()[0] in {"Z", "X"}:
            return ProcessIdentityReadResult(code=PROCESS_EXITED, detail="process_exited_during_read")
        return ProcessIdentityReadResult(code=STALE_STATE, detail=f"proc_identity_entry_missing:{exc}")
    except (OSError, UnicodeError, ValueError) as exc:
        return ProcessIdentityReadResult(
            code=STALE_STATE,
            detail=f"proc_identity_read_failed:{type(exc).__name__}:{exc}",
        )
    if first_start_time != second_start_time:
        return ProcessIdentityReadResult(
            code=STALE_STATE,
            detail="process_changed_while_reading_procfs",
        )
    return ProcessIdentityReadResult(
        code=IDENTITY_OBSERVED,
        identity=ProcessIdentity(
            pid=pid,
            pgid=pgid,
            proc_start_time_ticks=first_start_time,
            executable=executable,
            cmdline=cmdline,
            cwd=cwd,
            run_id=run_id,
        ),
    )


def compare_process_identity(
    expected: ProcessIdentity, observed: ProcessIdentity
) -> tuple[str, ...]:
    fields = (
        "pid",
        "pgid",
        "proc_start_time_ticks",
        "executable",
        "cmdline",
        "cwd",
        "run_id",
    )
    return tuple(
        field for field in fields if getattr(expected, field) != getattr(observed, field)
    )


def _runtime_dir_is_safe(runtime_dir: str, expected_cwd: str) -> bool:
    try:
        resolved = Path(runtime_dir).resolve()
        resolved.relative_to(RUNTIME_ROOT.resolve())
    except (OSError, ValueError):
        return False
    return resolved == Path(expected_cwd).resolve()


def validate_process_identity(
    item: dict[str, Any],
    *,
    run_id: str,
    identity_reader: Callable[[int], ProcessIdentityReadResult] | None = None,
) -> ProcessIdentityDecision:
    """Decide whether one persisted process entry may receive a signal."""
    node_id = str(item.get("node_id")) if item.get("node_id") else None
    try:
        payload = item["process_identity"]
        if not isinstance(payload, dict):
            raise ValueError("process_identity must be an object")
        expected = ProcessIdentity.from_dict(payload)
        pid = int(item["pid"])
        pgid = int(item["pgid"])
    except (KeyError, TypeError, ValueError) as exc:
        return ProcessIdentityDecision(
            code=STALE_STATE,
            node_id=node_id,
            pid=None,
            signal_allowed=False,
            detail=f"invalid_process_entry:{exc}",
        )

    state_mismatches: list[str] = []
    if not node_id:
        state_mismatches.append("node_id")
    if item.get("run_id") != run_id or expected.run_id != run_id:
        state_mismatches.append("run_id")
    if pid != expected.pid:
        state_mismatches.append("pid")
    if pgid != expected.pgid:
        state_mismatches.append("pgid")
    if not _runtime_dir_is_safe(str(item.get("runtime_dir", "")), expected.cwd):
        state_mismatches.append("runtime_dir")
    if state_mismatches:
        return ProcessIdentityDecision(
            code=STALE_STATE,
            node_id=node_id,
            pid=pid,
            signal_allowed=False,
            mismatches=tuple(state_mismatches),
            expected=expected,
            detail="persisted_state_is_internally_inconsistent",
        )

    reader = identity_reader or read_process_identity
    read_result = reader(pid)
    if read_result.code == PROCESS_EXITED:
        return ProcessIdentityDecision(
            code=PROCESS_EXITED,
            node_id=node_id,
            pid=pid,
            signal_allowed=False,
            expected=expected,
        )
    if read_result.code != IDENTITY_OBSERVED or read_result.identity is None:
        return ProcessIdentityDecision(
            code=STALE_STATE,
            node_id=node_id,
            pid=pid,
            signal_allowed=False,
            expected=expected,
            detail=read_result.detail or "process_identity_unavailable",
        )

    observed = read_result.identity
    mismatches = compare_process_identity(expected, observed)
    if mismatches:
        return ProcessIdentityDecision(
            code=PROCESS_IDENTITY_MISMATCH,
            node_id=node_id,
            pid=pid,
            signal_allowed=False,
            mismatches=mismatches,
            expected=expected,
            observed=observed,
        )
    return ProcessIdentityDecision(
        code=IDENTITY_MATCH,
        node_id=node_id,
        pid=pid,
        signal_allowed=True,
        expected=expected,
        observed=observed,
    )


def _validate_processes(
    processes: list[dict[str, Any]],
    *,
    run_id: str,
    identity_reader: Callable[[int], ProcessIdentityReadResult] | None = None,
) -> list[ProcessIdentityDecision]:
    if not run_id or not processes:
        return [
            ProcessIdentityDecision(
                code=STALE_STATE,
                node_id=None,
                pid=None,
                signal_allowed=False,
                detail="state_requires_run_id_and_processes",
            )
        ]
    try:
        pids = [int(item["pid"]) for item in processes]
        pgids = [int(item["pgid"]) for item in processes]
        node_ids = [str(item["node_id"]) for item in processes]
    except (KeyError, TypeError, ValueError) as exc:
        return [
            ProcessIdentityDecision(
                code=STALE_STATE,
                node_id=None,
                pid=None,
                signal_allowed=False,
                detail=f"invalid_process_collection:{exc}",
            )
        ]
    if (
        len(set(pids)) != len(pids)
        or len(set(pgids)) != len(pgids)
        or len(set(node_ids)) != len(node_ids)
    ):
        return [
            ProcessIdentityDecision(
                code=STALE_STATE,
                node_id=None,
                pid=None,
                signal_allowed=False,
                detail="duplicate_pid_pgid_or_node_id",
            )
        ]
    return [
        validate_process_identity(
            item,
            run_id=run_id,
            identity_reader=identity_reader,
        )
        for item in processes
    ]


def _terminate_process_groups(
    processes: list[dict[str, Any]],
    *,
    run_id: str,
    term_timeout_s: float = 10.0,
    kill_timeout_s: float = 2.0,
    identity_reader: Callable[[int], ProcessIdentityReadResult] | None = None,
    signal_sender: Callable[[int, int], None] | None = None,
    individual: bool = False,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[ProcessIdentityDecision]:
    """Stop verified process groups or a single verified process."""
    decisions = _validate_processes(
        processes,
        run_id=run_id,
        identity_reader=identity_reader,
    )
    if any(
        row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
        for row in decisions
    ):
        return decisions

    managed_pids = {row.pid for row in decisions if row.code == IDENTITY_MATCH}
    if not managed_pids:
        return decisions
    sender = signal_sender or (os.kill if individual else getattr(os, "killpg", None))
    if sender is None:
        raise HarnessError("process-group signalling requires Linux/WSL")
    signal_target = "pid" if individual else "pgid"
    for item, row in reversed(list(zip(processes, decisions))):
        if row.code != IDENTITY_MATCH:
            continue
        try:
            sender(int(item[signal_target]), SIGTERM)
        except ProcessLookupError:
            continue

    deadline = monotonic() + max(0.0, term_timeout_s)
    while True:
        decisions = _validate_processes(
            processes,
            run_id=run_id,
            identity_reader=identity_reader,
        )
        managed = [row for row in decisions if row.pid in managed_pids]
        if all(row.code == PROCESS_EXITED for row in managed):
            return decisions
        if any(
            row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
            for row in managed
        ):
            return decisions
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(0.25, remaining))

    # Re-read identity immediately before escalation. A reused PID must never
    # inherit the previous process's eligibility for SIGKILL.
    decisions = _validate_processes(
        processes,
        run_id=run_id,
        identity_reader=identity_reader,
    )
    by_pid = {row.pid: row for row in decisions}
    for item in reversed(processes):
        row = by_pid.get(int(item["pid"]))
        if row is None or row.code != IDENTITY_MATCH:
            continue
        try:
            sender(int(item[signal_target]), SIGKILL)
        except ProcessLookupError:
            continue

    deadline = monotonic() + max(0.0, kill_timeout_s)
    while True:
        decisions = _validate_processes(
            processes,
            run_id=run_id,
            identity_reader=identity_reader,
        )
        managed = [row for row in decisions if row.pid in managed_pids]
        if all(row.code == PROCESS_EXITED for row in managed):
            return decisions
        if any(
            row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
            for row in managed
        ):
            return decisions
        remaining = deadline - monotonic()
        if remaining <= 0:
            return decisions
        sleep(min(0.1, remaining))


def _cleanup_harness_state(processes: list[dict[str, Any]]) -> None:
    """Remove only PID files rooted under this harness runtime directory."""
    runtime_root = RUNTIME_ROOT.resolve()
    for item in processes:
        runtime_dir = Path(str(item.get("runtime_dir", ""))).resolve()
        try:
            runtime_dir.relative_to(runtime_root)
        except ValueError as exc:
            raise HarnessError(
                f"{STALE_STATE}: unsafe runtime_dir in harness state: {runtime_dir}"
            ) from exc
        pid_path = runtime_dir / "px4.pid"
        if pid_path.exists():
            pid_path.unlink()
    if STATE_PATH.exists():
        STATE_PATH.unlink()


def start_harness(manifest_path: Path, *, headless: bool) -> None:
    manifest = load_manifest(manifest_path)
    current_state = read_state()
    if _validate_start_state(current_state, manifest=manifest, manifest_path=manifest_path, headless=headless):
        print(f"Harness already running: run_id={current_state['run_id']}")
        return
    environment = preflight(manifest)
    world_path = Path(environment["world_path"]).resolve()
    world_bytes = world_path.read_bytes()
    world_digest = hashlib.sha256(canonical_world_bytes(world_bytes)).hexdigest()
    world_file_digest = hashlib.sha256(world_bytes).hexdigest()
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    state: dict[str, Any] = {
        "version": "1.2",
        "run_id": run_id,
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": _manifest_digest(manifest),
        "started_at": utc_now(),
        "mode": "headless" if headless else "gui",
        "px4_dir": str(environment["px4_dir"]),
        "px4_commit": environment["px4_commit"],
        "gazebo_version": environment["gazebo_version"],
        "world_name": manifest["world_name"],
        "world_path": str(world_path),
        "world_sha256": world_digest,
        "world_sha256_scheme": WORLD_SHA256_SCHEME,
        "world_file_sha256": world_file_digest,
        "required_udp_ports": [
            {"host": host, "port": port, "owner": owner}
            for host, port, owner in required_udp_ports(manifest)
        ],
        "runtime_listener_udp_ports": [
            {"host": host, "port": port, "owner": owner}
            for host, port, owner in runtime_listener_udp_ports(manifest)
        ],
        "processes": [],
    }
    opened_logs: list[Any] = []
    try:
        for index, vehicle in enumerate(manifest["vehicles"]):
            runtime_dir = resolve_vehicle_runtime_dir(str(vehicle["runtime_dir"]))
            runtime_dir.mkdir(parents=True, exist_ok=True)
            stdout_handle = (runtime_dir / "stdout.log").open("ab", buffering=0)
            stderr_handle = (runtime_dir / "stderr.log").open("ab", buffering=0)
            opened_logs.extend((stdout_handle, stderr_handle))
            command = [
                str(environment["binary"]),
                "-i",
                str(vehicle["px4_instance"]),
                "-d",
                str(environment["etc_dir"]),
            ]
            process_environment = px4_environment(
                manifest,
                vehicle,
                environment=environment,
                headless=headless,
                standalone=index > 0,
            )
            process_environment[HARNESS_RUN_ID_ENV] = run_id
            process = subprocess.Popen(
                command,
                cwd=runtime_dir,
                env=process_environment,
                stdin=subprocess.DEVNULL,
                stdout=stdout_handle,
                stderr=stderr_handle,
                start_new_session=True,
            )
            process_row = {
                "kind": "px4",
                "node_id": vehicle["node_id"],
                "pid": process.pid,
                "pgid": process.pid,
                "run_id": run_id,
                "owns_gazebo": index == 0,
                "runtime_dir": str(runtime_dir.resolve()),
                "process_identity": None,
            }
            state["processes"].append(process_row)
            (runtime_dir / "px4.pid").write_text(str(process.pid), encoding="ascii")
            _write_state(state)

            identity_result = read_process_identity(process.pid)
            identity = identity_result.identity
            if identity_result.code != IDENTITY_OBSERVED or identity is None:
                raise HarnessError(
                    f"failed to capture process identity for {vehicle['node_id']}: "
                    f"{identity_result.code}:{identity_result.detail}"
                )
            if identity.pgid != process.pid or identity.run_id != run_id:
                raise HarnessError(
                    f"captured process identity is not bound to run {run_id}: "
                    f"pid={identity.pid} pgid={identity.pgid} run_id={identity.run_id!r}"
                )
            process_row["pgid"] = identity.pgid
            process_row["process_identity"] = identity.to_dict()
            _write_state(state)
            wait_for_model(
                str(vehicle["gazebo_model_name"]),
                process,
                timeout_s=75.0 if index == 0 else 45.0,
            )
            print(f"{vehicle['node_id']} ready: pid={process.pid}")
        try:
            from .gazebo_evidence import capture_server_processes
        except ImportError:
            from gazebo_evidence import capture_server_processes
        state["gazebo_processes"] = capture_server_processes(state)
        _write_state(state)
        print()
        print_mapping_table(manifest)
        print(f"\nHarness state: {STATE_PATH}")
    except Exception as exc:
        processes = list(state["processes"])
        if not processes:
            raise
        try:
            decisions = _terminate_process_groups(processes, run_id=run_id)
        except Exception as cleanup_exc:
            _write_state(state)
            raise HarnessError(
                f"start failed ({exc}); identity-safe cleanup failed: {cleanup_exc}"
            ) from exc
        unsafe = [
            row
            for row in decisions
            if row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
        ]
        remaining = [row for row in decisions if row.code == IDENTITY_MATCH]
        if unsafe or remaining:
            _write_state(state)
            problem = unsafe or remaining
            raise HarnessError(
                f"start failed ({exc}); cleanup refused/incomplete: "
                + json.dumps([row.to_dict() for row in problem], sort_keys=True)
            ) from exc
        cleanup = _wait_for_cleanup(state)
        if not cleanup["clean"]:
            raise HarnessError(f"start failed ({exc}); cleanup_incomplete:"
                               + json.dumps(cleanup, sort_keys=True)) from exc
        _cleanup_harness_state(processes)
        raise
    finally:
        for handle in opened_logs:
            handle.close()


def _live_group_members(processes: list[dict[str, Any]]) -> list[int]:
    """Observe children that can outlive a PX4 group leader."""
    if os.name != "posix" or not processes:
        return []
    groups = {int(row["pgid"]) for row in processes}
    live = []
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            stat = (path / "stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        comm_end = stat.rfind(") ")
        fields = stat[comm_end + 2:].split()
        if (comm_end >= 0 and len(fields) >= 3 and fields[0] not in {"Z", "X"}
                and fields[2].isdecimal() and int(fields[2]) in groups):
            live.append(int(path.name))
    return sorted(live)


def _wait_for_cleanup(
    state: dict[str, Any],
    *,
    timeout_s: float = 10.0,
    world_probe: Callable[[], list[str]] = _running_gazebo_worlds,
    port_probe: Callable[[str, int], bool] = udp_port_available,
    process_probe: Callable[[list[dict[str, Any]]], list[int]] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait for the world, process groups and their own UDP bindings to exit."""
    expected_world = str(state.get("world_name", ""))
    legacy_port_list = "runtime_listener_udp_ports" not in state
    runtime_ports = list(state.get("runtime_listener_udp_ports", []))
    port_rows = []
    for row in state.get("required_udp_ports", []):
        owner = row.get("owner")
        # Legacy state mixed listeners into the required list with this label
        # suffix. Leave any unlabeled or unrecognized row required.
        if legacy_port_list and isinstance(owner, str) and owner.endswith(RUNTIME_LISTENER_SUFFIX):
            runtime_ports.append(row)
        elif (legacy_port_list and row.get("host") == "127.0.0.1"
              and isinstance(owner, str) and owner.endswith(PX4_UDP_LOCAL_SUFFIXES)):
            port_rows.append({**row, "host": PX4_UDP_BIND_HOST})
        else:
            port_rows.append(row)
    deadline = monotonic() + max(0.0, timeout_s)
    while True:
        live_members = (process_probe or _live_group_members)(list(state.get("processes", [])))
        worlds = world_probe()
        ports = []
        for row in port_rows:
            host = str(row.get("host", ""))
            port = int(row.get("port", 0))
            ports.append(
                {
                    "host": host,
                    "port": port,
                    "owner": row.get("owner"),
                    "available": bool(host and port and port_probe(host, port)),
                }
            )
        world_stopped = not expected_world or expected_world not in worlds
        ports_released = all(row["available"] for row in ports)
        clean = not live_members and world_stopped and ports_released
        evidence = {
            "clean": clean,
            "expected_world": expected_world or None,
            "observed_worlds": worlds,
            "world_stopped": world_stopped,
            "ports_released": ports_released,
            "live_group_member_pids": live_members,
            "ports": ports,
            "runtime_listener_udp_ports": runtime_ports,
        }
        if clean or monotonic() >= deadline:
            return evidence
        sleep(0.25)


def stop_harness() -> dict[str, Any]:
    state = read_state()
    if not state:
        print("No harness state found; nothing to stop.")
        return {
            "status": "stopped",
            "idempotent": True,
            "processes": [],
            "cleanup": {"clean": True},
        }
    processes = list(state.get("processes", []))
    run_id = str(state.get("run_id", ""))
    decisions = _terminate_process_groups(
        processes,
        run_id=run_id,
    )
    unsafe = [
        row
        for row in decisions
        if row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH}
    ]
    if unsafe:
        raise HarnessError(
            f"{unsafe[0].code}: "
            + json.dumps([row.to_dict() for row in unsafe], sort_keys=True)
        )
    remaining = [row for row in decisions if row.code == IDENTITY_MATCH]
    if remaining:
        raise HarnessError(
            "failed to stop harness processes: "
            + json.dumps([row.to_dict() for row in remaining], sort_keys=True)
        )
    cleanup = _wait_for_cleanup(state, timeout_s=2)
    # A server can outlive its PX4 group leader. The group is no longer
    # eligible for another signal. Use the recorded server identity instead.
    gazebo_decisions = []
    pending_exit_checks = []
    gazebo_groups = {row["pgid"] for row in processes if row.get("owns_gazebo")}
    for server in state.get("gazebo_processes", []):
        if (server.get("kind") == "gazebo" and server.get("pgid") in gazebo_groups
                and server.get("pid") in cleanup["live_group_member_pids"]):
            [decision] = _terminate_process_groups([server], run_id=run_id, individual=True)
            if decision.code == STALE_STATE and (decision.detail or "").startswith((
                "proc_identity_read_failed:", "proc_identity_entry_missing:", "proc_stat_unavailable:",
            )):
                pending_exit_checks.append((len(gazebo_decisions), server))
            gazebo_decisions.append(decision)
    if pending_exit_checks:
        # A server may be exiting after its group was signalled. Observe
        # cleanup within the usual budget, then confirm the recorded PID has
        # exited. An incomplete identity never authorizes a signal or state removal.
        cleanup = _wait_for_cleanup(state)
        if cleanup["clean"]:
            for index, server in pending_exit_checks:
                confirmed = validate_process_identity(server, run_id=run_id)
                if confirmed.code in {PROCESS_EXITED, PROCESS_IDENTITY_MISMATCH}:
                    gazebo_decisions[index] = confirmed
    if any(row.code in {STALE_STATE, PROCESS_IDENTITY_MISMATCH} for row in gazebo_decisions):
        raise HarnessError("gazebo_cleanup_identity_invalid:"
                           + json.dumps([row.to_dict() for row in gazebo_decisions], sort_keys=True))
    if not cleanup["clean"]:
        cleanup = _wait_for_cleanup(state)
    if not cleanup["clean"]:
        raise HarnessError(
            "cleanup_incomplete:" + json.dumps(cleanup, sort_keys=True)
        )
    _cleanup_harness_state(processes)
    payload = {
        "status": "stopped",
        "idempotent": False,
        "run_id": state.get("run_id"),
        "processes": [row.to_dict() for row in decisions],
        "gazebo_processes": [row.to_dict() for row in gazebo_decisions],
        "cleanup": cleanup,
    }
    print(json.dumps(payload, indent=2))
    return payload


def collect_health(
    manifest: dict[str, Any],
    *,
    timeout_s: float,
    stability_window_s: float = 10.0,
    **kwargs: Any,
) -> dict[str, Any]:
    """Compatibility entrypoint for the authoritative health module."""
    try:
        from .health import collect_health as collect
    except ImportError:
        from health import collect_health as collect  # type: ignore

    return collect(
        manifest,
        timeout_s=timeout_s,
        stability_window_s=stability_window_s,
        **kwargs,
    )


#: 判定"这份 manifest 是否装配了成像相机"的模型名片段。
#:
#: ⚠️ 判据读的是 **manifest 内容**（`gazebo_model_name`），不是**文件名**。
#: 文件名可以随便起；按名字判断的话，一个改名后的无相机 manifest 会被误判成
#: 有相机 —— 而误判的方向恰好是"以为有相机"，也就是把问题藏起来。
CAMERA_MODEL_MARKERS = ("mono_cam", "depth", "camera")


def manifest_has_camera(manifest: dict[str, Any]) -> bool:
    """这份 manifest 是否装配了成像相机。

    为什么需要这个判据：**没有相机的仿真看起来完全正常** ——
    端口对、health ready、飞机能飞，只有相机动作会失败。
    所以"这次跑的是哪一份"必须能被显式问出来。
    """
    for vehicle in manifest.get("vehicles", []) or []:
        if not isinstance(vehicle, dict):
            continue
        model = str(vehicle.get("gazebo_model_name") or "").lower()
        if any(marker in model for marker in CAMERA_MODEL_MARKERS):
            return True
    return False


def camera_models(manifest: dict[str, Any]) -> list[str]:
    """列出带相机的模型名，供报告里正面确认"这次跑的确实是相机版"。"""
    names = []
    for vehicle in manifest.get("vehicles", []) or []:
        if not isinstance(vehicle, dict):
            continue
        model = str(vehicle.get("gazebo_model_name") or "")
        if any(marker in model.lower() for marker in CAMERA_MODEL_MARKERS):
            names.append(model)
    return names


def _normalized_path_text(path: Path | str) -> str:
    """把一个路径归一化成可比较的字符串。

    为什么需要：实测中"同一份配置"会以不同写法出现在两侧 ——
    一侧绝对路径、一侧相对路径；Windows 用反斜杠、WSL 用正斜杠。
    直接字符串比较会**误报"不一致"**，而误报会让这个检查失去可信度。
    """
    text = str(path).strip().replace("\\", "/")
    # 折叠重复斜杠（除开头的双斜杠，如 UNC）
    while "//" in text[1:]:
        text = text.replace("//", "/")
    return text.rstrip("/")


def _same_manifest(a: Path | str | None, b: Path | str | None) -> bool | None:
    """两份路径是否指向同一份配置。任一侧缺失时返回 None（未知）。

    比较**文件名 + 归一化路径的后缀**：文件名相同且其中一个路径是另一个的后缀，
    即视为同一份。这样 `/mnt/d/repo/x/a.json` 与 `D:/repo/x/a.json`
    在文件名一致时也判为同一份 —— 跨 WSL/Windows 的路径本来就无法逐字符比较。
    """
    if a is None or b is None:
        return None
    left, right = _normalized_path_text(a), _normalized_path_text(b)
    if left == right:
        return True
    left_name, right_name = left.rsplit("/", 1)[-1], right.rsplit("/", 1)[-1]
    if left_name != right_name:
        return False
    # 文件名相同：再看一方是否是另一方的路径后缀（容忍挂载点/盘符写法不同）
    return left.endswith(right) or right.endswith(left)


def preflight_manifest(
    manifest: dict[str, Any],
    *,
    repo_root: Path,
    worktrees_root: Path | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """启动前的自检：把三种"看起来正常、实际不可用"的状态主动报出来。

    检查项
    ------
    ① **这份 manifest 有没有相机。** 无相机是**警告**不是错误 —— 无相机仿真本身
       是合法用途，报成错误会破坏现有工作流。但它必须被**说出来**：否则"只有相机
       动作会失败"这件事在别处完全看不出来。
    ② **harness state 是否可读，或存在于别的仓库。** 本地路径与启停使用同一个
       运行目录解析规则。默认检查当前仓库的 `.runtime/px4_gazebo`，也可用
       `UAV_SIM_RUNTIME_ROOT` 指定目录。不同工作区的证据不能混作一次运行。
    ③ **当前实际在跑的是不是被检查的这一份。** 这一条是 2026-10-09 补的，
       起因是一次实测：调用方拿**相机** manifest 跑本检查，而实际在跑的是
       **默认** manifest，结果报了 `camera.present=True`、`ok: True` ——
       因为检查①只回答"你给我的这份有没有相机"，**不回答"现在跑的是哪一份"**。
       于是世界里的 `x500_0/1/2`（无相机）被当成了相机版。

    判据读 harness state 里的 `manifest_path`，**不靠模型名反推** ——
    状态里直接记着"用的是哪一份配置"，推断是多余的且会错。

    Returns:
        可 ``json.dumps`` 的报告。``ok`` 为 False 表示存在 error 级发现。
    """
    findings: list[dict[str, Any]] = []

    has_camera = manifest_has_camera(manifest)
    models = camera_models(manifest)
    if not has_camera:
        findings.append({
            "code": "manifest_has_no_camera",
            "severity": "warning",
            "detail": (
                "这份 manifest 没有装配成像相机。仿真能正常启动、health 会 ready、"
                "飞机能飞 —— **只有相机动作会失败**。若本次要做感知相关验收，"
                "请改用 three_uav_mono_cam_sitl.json。"
            ),
        })

    local_state = resolve_runtime_root(repo_root) / STATE_FILENAME
    state: dict[str, Any] | None = None
    state_status = "missing"
    try:
        state = _read_optional_state(local_state)
        if state is not None:
            state_status = "readable"
    except OSError as exc:
        state_status = "unreadable"
        findings.append({
            "code": "harness_state_unreadable",
            "severity": "error",
            "path": str(local_state),
            "detail": f"当前系统无法读取仿真状态 {local_state}：{exc}。请在运行仿真的系统中预检，或指定可读取的运行目录。",
        })
    except (UnicodeError, json.JSONDecodeError, HarnessError) as exc:
        state_status = "invalid"
        findings.append({
            "code": "harness_state_invalid",
            "severity": "error",
            "path": str(local_state),
            "detail": f"仿真状态格式无效 {local_state}：{exc}。",
        })

    other_states: set[Path] = set()
    unreadable_worktrees: dict[str, str] = {}
    if worktrees_root is not None:
        try:
            checkouts = sorted(worktrees_root.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            checkouts = []
        except OSError as exc:
            checkouts = []
            unreadable_worktrees[str(worktrees_root)] = str(exc)
        relative_paths = {DEFAULT_RUNTIME_DIR / STATE_FILENAME}
        if local_state.is_relative_to(repo_root):
            relative_paths.add(local_state.relative_to(repo_root))
        try:
            resolved_local_state = local_state.resolve()
        except (OSError, RuntimeError):
            resolved_local_state = local_state.absolute()
        for checkout in checkouts:
            for relative_path in relative_paths:
                candidate = checkout / relative_path
                if candidate.absolute() == local_state.absolute():
                    continue
                try:
                    if stat.S_ISREG(candidate.stat().st_mode) and candidate.resolve() != resolved_local_state:
                        other_states.add(candidate)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except (OSError, RuntimeError) as exc:
                    unreadable_worktrees[str(candidate)] = str(exc)

    if unreadable_worktrees:
        findings.append({
            "code": "worktree_state_scan_incomplete",
            "severity": "warning",
            "detail": "当前系统无法检查部分其他工作区的仿真状态，可在 WSL 内复查。",
            "paths": sorted(unreadable_worktrees),
            "errors": unreadable_worktrees,
        })

    if other_states:
        # 本仓库有没有状态都要报 —— 两者都有更危险：本仓库那份可能是**旧的**，
        # 而 Runtime 恰好会读它。
        #
        # detail 里**直接带上路径**：`paths` 字段是给机器读的，而这句话是给人读的。
        # 让人再去翻 JSON 才能知道是哪个 worktree，等于没说。
        paths = [str(path) for path in sorted(other_states)]
        listed = "、".join(paths)
        local_detail = {
            "missing": "本仓库没有这份状态。",
            "readable": "本仓库也有一份，但它可能来自更早的运行。",
            "unreadable": "当前系统无法读取本仓库的状态。",
            "invalid": "本仓库的状态格式无效。",
        }[state_status]
        findings.append({
            "code": "state_in_other_worktree",
            "severity": "error",
            "local_state_present": None if state_status == "unreadable" else state_status != "missing",
            "detail": (
                f"仿真状态存在于别的仓库：{listed}。"
                f"本次检查读取 {local_state}。{local_detail}"
                " 请确认启动和标定使用同一工作区和运行目录。"
            ),
            "paths": paths,
        })

    # --- ③ 实际在跑的是不是被检查的这一份 ---------------------------------
    running_path = (str(state.get("manifest_path") or "") or None) if state is not None else None

    matches = _same_manifest(running_path, manifest_path)
    if matches is False:
        findings.append({
            "code": "running_manifest_mismatch",
            "severity": "error",
            "checked": str(manifest_path),
            "running": running_path,
            "detail": (
                f"本检查针对的是 {manifest_path}，但**当前实际在跑的是 {running_path}**。"
                "这两份配置不是同一份 —— 例如一份带相机、一份不带。"
                "结论（含「有没有相机」）只对**被检查的那份**成立，"
                "不能据此认为正在运行的仿真具备该能力。"
                " 要么用同一份配置重启仿真，要么用实际在跑的那份跑本检查。"
            ),
        })

    return {
        "ok": not any(f["severity"] == "error" for f in findings),
        "camera": {"present": has_camera, "models": models},
        "manifest": {
            "path": str(manifest_path) if manifest_path is not None else None,
            "vehicle_count": len([v for v in (manifest.get("vehicles") or []) if isinstance(v, dict)]),
        },
        # 给出**肯定**的比对结论，而不是让人靠"没有警告"推断。
        "running_manifest": {
            "path": running_path,
            "matches_checked": matches,
        },
        "harness_state": {"path": str(local_state), "status": state_status},
        "repo_root": str(repo_root),
        "findings": findings,
    }


def _default_worktrees_root(repo_root: Path) -> Path | None:
    """默认的 worktree 父目录。

    本项目的约定是 ``<父目录>/<repo 名>-worktrees/``。找不到就返回 None ——
    不能瞎猜一个目录然后据它报警。
    """
    candidate = repo_root.parent / f"{repo_root.name}-worktrees"
    return candidate if candidate.is_dir() else None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-config", "mapping", "start", "preflight"):
        command = subparsers.add_parser(name)
        command.add_argument(
            "--config",
            type=Path,
            default=DEFAULT_MANIFEST_PATH,
        )
        if name == "start":
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--headless", action="store_true")
            mode.add_argument("--gui", action="store_true")
        if name == "preflight":
            # 允许调用方指定仓库根与 worktree 父目录：即"仿真跑在哪个仓库"这件事
            # 由调用方决定，而不是从本文件位置推断 —— 推断在跨仓库场景下会出错。
            command.add_argument("--repo-root", type=Path, default=REPO_ROOT)
            command.add_argument("--worktrees-root", type=Path, default=None)
    subparsers.add_parser("stop")
    return parser


@contextmanager
def _lifecycle_lock():
    """Serialize CLI start/stop for the same state directory."""
    if os.name != "posix":
        yield
        return
    import fcntl

    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    with (RUNTIME_ROOT / "harness.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "validate-config":
            manifest = load_manifest(args.config)
            print(json.dumps({"status": "valid", "vehicles": mapping_rows(manifest)}, indent=2))
        elif args.command == "mapping":
            print_mapping_table(load_manifest(args.config))
        elif args.command == "start":
            with _lifecycle_lock():
                start_harness(args.config, headless=bool(args.headless))
        elif args.command == "preflight":
            manifest = load_manifest(args.config)
            repo_root = Path(args.repo_root)
            worktrees_root = (
                Path(args.worktrees_root) if args.worktrees_root is not None
                else _default_worktrees_root(repo_root)
            )
            report = preflight_manifest(
                manifest,
                repo_root=repo_root,
                worktrees_root=worktrees_root,
                manifest_path=Path(args.config),
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            # 退出码是调用方（ops.sh 等）唯一能可靠消费的信号。
            # 若错位时仍返回 0，调用方就只能解析文字判断，那迟早会失效。
            return 0 if report["ok"] else 1
        elif args.command == "stop":
            with _lifecycle_lock():
                stop_harness()
    except (HarnessError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
