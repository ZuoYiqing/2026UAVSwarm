"""Scope long-lived fixed translations to the selected approved SITL trial."""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

import harness
from calibration import FIXED_TRANSLATION_MAX_ERROR_M, read_origin_context
from evidence import timestamp_seconds
from gazebo_evidence import capture_poses, server_identity
from ground_reference import from_managed_world
from runtime_evidence import (
    THREE_SERIAL_CALIBRATION_SCOPE, TRIAL_CALIBRATION_SCOPE, TRIAL_CALIBRATION_TTL_MS, loopback_api_base, publish,
)

try:
    from .observe_sitl_gazebo_poses import TRANSPORT_ENV, transport_environment
    from .verify_sitl_safety_approval import REPO_ROOT, _pinned_bytes, verify
except ImportError:
    from observe_sitl_gazebo_poses import TRANSPORT_ENV, transport_environment
    from verify_sitl_safety_approval import REPO_ROOT, _pinned_bytes, verify


CAMERA_CONFIG = REPO_ROOT / "simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json"
IDENTITY_PROBE_INTERVAL_S = 8.0
MODEL_PROBE_DURATION_S = 0.4
CONFIRMED_PROCESS_LOSS = {harness.PROCESS_EXITED, harness.PROCESS_IDENTITY_MISMATCH}


def _px4_identity_change(vehicle: dict, anchor: dict) -> str | None:
    try:
        observed = read_origin_context(vehicle)
    except ValueError as exc:
        if str(exc) in {f"calibration_{reason}" for reason in CONFIRMED_PROCESS_LOSS}:
            return "calibration_process_changed"
        return None
    except (OSError, RuntimeError, TimeoutExpired):
        return None
    context = anchor["context"]
    if observed["run_id"] != context["run_id"] or observed["process_identity"] != context["process_identity"]:
        return "calibration_process_changed"
    if observed["origin"] != context["origin"]:
        return "calibration_origin_changed"
    return None


class TrialCalibration:
    """Pin the approval and retire each anchor after an observed identity change."""

    def __init__(
        self, approval_file: Path, config: Path, state_path: Path, run_id: str, runtime_base: str,
        *, three_serial_policy: bool = False,
    ):
        self.approval_file = approval_file.resolve(strict=True)
        raw = verify(revision=2, uav01_round2=not three_serial_policy, three_serial_policy=three_serial_policy,
                     exported_file=self.approval_file)
        self.approval = json.loads(raw)
        self.approval_sha256 = hashlib.sha256(raw).hexdigest()
        self.calibration_scope = THREE_SERIAL_CALIBRATION_SCOPE if three_serial_policy else TRIAL_CALIBRATION_SCOPE
        self.run_id = run_id
        self.runtime_base = loopback_api_base(runtime_base)
        self.state_path = state_path.resolve()
        self.revoked: set[str] = set()
        self.pending: dict[str, dict[str, Any]] = {}

        if config.resolve() != CAMERA_CONFIG.resolve() or self.state_path != harness.STATE_PATH.resolve():
            raise ValueError("trial_calibration_requires_managed_mono_cam")
        self.manifest_path = config.resolve()
        self.manifest = harness.load_manifest(config)
        state = harness.read_state(self.state_path)
        if not state or state.get("run_id") != run_id:
            raise ValueError("trial_calibration_run_changed")
        environment = self.approval["environment"]
        self.ground = from_managed_world(self.manifest, state)
        version_binding = {
            "manifest_path": str(self.manifest_path),
            "px4_commit": environment["px4_commit"],
            "gazebo_version": environment["gazebo_sim_version"],
            **{key: self.approval[key] for key in ("scene_id", "map_version", "world_sha256", "world_sha256_scheme")},
        }
        observed = {**state, **self.ground}
        for key, expected in version_binding.items():
            if observed.get(key) != expected:
                raise ValueError(f"trial_calibration_approval_world_mismatch:{key}:"
                                 f"expected={expected},observed={observed.get(key)},px4_dir={state.get('px4_dir')}")
        self.gazebo_processes = state["gazebo_processes"]
        if not server_identity(state)["process_identity_valid"]:
            raise ValueError("trial_calibration_gazebo_identity_invalid")
        transport = transport_environment(self.gazebo_processes)
        if not server_identity(state)["process_identity_valid"]:
            raise ValueError("trial_calibration_gazebo_identity_invalid")
        for key in TRANSPORT_ENV:
            if key in transport:
                os.environ[key] = transport[key]
            else:
                os.environ.pop(key, None)
        model_root = Path(state["px4_dir"]) / "Tools/simulation/gz/models"
        for name, digest in environment["installed_model_sdf_hashes_sha256"].items():
            _pinned_bytes(model_root / name / "model.sdf", digest, checkout=False)

    def validate_binding(self, ground: dict) -> None:
        if ground != self.ground:
            raise ValueError("trial_calibration_approval_world_mismatch")
        _pinned_bytes(self.approval_file, self.approval_sha256, checkout=False)

    def scoped_evidence(self, row: dict[str, Any]) -> dict[str, Any]:
        if row["node_id"] in self.revoked:
            raise ValueError("trial_calibration_anchor_revoked")
        if row["context"]["run_id"] != self.run_id:
            raise ValueError("trial_calibration_run_changed")
        details = row["evidence"]
        fixed = details["fixed_translation"]
        if (row["scene_id"] != self.ground["scene_id"] or row["map_version"] != self.ground["map_version"]
                or fixed["world_sha256"] != self.ground["world_sha256"]
                or not 0 <= fixed["maximum_error_m"] <= FIXED_TRANSLATION_MAX_ERROR_M):
            raise ValueError("trial_calibration_fixed_translation_unverified")
        authorization = {"scope": self.calibration_scope, "approval_sha256": self.approval_sha256}
        return {**row, "valid_for_ms": TRIAL_CALIBRATION_TTL_MS,
                "evidence": {**details, "fixed_translation": {**fixed, "authorization": authorization}}}

    def can_wait(self, preserved: dict[str, tuple[dict[str, Any], bool]], required_s: float) -> bool:
        now = datetime.now(timezone.utc).timestamp()
        for vehicle in self.manifest["vehicles"]:
            node_id = vehicle["node_id"]
            anchor, accepted = preserved.get(node_id, ({}, False))
            if not accepted or node_id in self.revoked:
                return False
            age_s = max(0.0, now - timestamp_seconds(anchor["source_timestamp"]))
            if anchor["valid_for_ms"] / 1000 - age_s < required_s:
                return False
        return True

    def _revoke(self, anchor: dict, reason: str) -> None:
        node_id = anchor["node_id"]
        self.revoked.add(node_id)
        self.pending[node_id] = {
            **anchor, "status": "unavailable", "valid": False, "origin_continuity": "unverified",
            "valid_for_ms": 60000, "source_timestamp": harness.utc_now(), "revocation_reason": reason,
        }

    def _identity_changes(self, state: dict, anchors: dict[str, dict]) -> dict[str, str]:
        if (state.get("gazebo_processes") != self.gazebo_processes
                or state.get("manifest_path") != str(self.manifest_path)
                or state.get("world_sha256") != self.ground["world_sha256"]):
            return dict.fromkeys(anchors, "calibration_world_changed")
        gazebo = server_identity(state)
        if any(row["code"] in CONFIRMED_PROCESS_LOSS for row in gazebo["processes"]):
            return dict.fromkeys(anchors, "calibration_world_changed")
        vehicles = [v for v in self.manifest["vehicles"] if v["node_id"] in anchors]
        with ThreadPoolExecutor(max_workers=len(vehicles) + 1) as workers:
            changes = {v["node_id"]: workers.submit(_px4_identity_change, v, anchors[v["node_id"]])
                       for v in vehicles}
            probe = (workers.submit(capture_poses, self.manifest["world_name"], MODEL_PROBE_DURATION_S)
                     if gazebo["process_identity_valid"] else None)
            try:
                poses = probe.result() if probe is not None else []
            except (ValueError, OSError, TimeoutExpired):
                poses = []
            result = {node: reason for node, future in changes.items() if (reason := future.result()) is not None}
        names = {v["gazebo_model_name"]: v["node_id"] for v in vehicles}
        for message in poses:
            for model in message.get("pose", []):
                node_id = names.get(model.get("name"))
                model_id = model.get("id")
                if (node_id is not None and type(model_id) is int and model_id > 0
                        and model_id != anchors[node_id]["context"]["model_id"]):
                    result.setdefault(node_id, "calibration_model_changed")
        return result

    def watch(self, preserved: dict[str, tuple[dict[str, Any], bool]]) -> None:
        state = harness.read_state(self.state_path)
        if not state or state.get("run_id") != self.run_id:
            return
        anchors = {node: row for node, (row, accepted) in preserved.items() if accepted and node not in self.revoked}
        if anchors:
            for node, reason in self._identity_changes(state, anchors).items():
                self._revoke(anchors[node], reason)
        for node, revocation in list(self.pending.items()):
            current = harness.read_state(self.state_path)
            if not current or current.get("run_id") != self.run_id:
                return
            try:
                response = publish(self.runtime_base, revocation, kind="calibration")
                received = response["response"]["calibration"]
                if response.get("http_status") != 200 or received.get("status") != "unavailable":
                    raise ValueError("coordinate_revocation_not_acknowledged")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"calibration_loop: {node} revocation pending ({exc})", flush=True)
                continue
            del self.pending[node]
            print(f"calibration_loop: {node} revoked ({revocation['revocation_reason']})", flush=True)
