"""Passive progress for an existing Runtime-owned plan; no execution authority."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import math
import os
from threading import Lock
from typing import Any, Callable
from uuid import uuid4

from uav_runtime.agent.executor import StepOutcome, plan_step_identity
from uav_runtime.http.schemas import GotoRequest
from uav_runtime.http.sitl_proposal import AXES, SitlPlanBlocked, position


DISPLAY_GRID_CELL_SIZE_M = 20.0


def unavailable_progress() -> dict[str, Any]:
    return {
        "contract_version": "1.0", "status": "unavailable", "mode": "LIVE",
        "source": "runtime_plan_executor", "mission_id": None, "run_id": None,
        "scene_id": None, "map_version": None, "source_timestamp": None,
        "completion_basis": None, "completion_pct": None,
        "waypoints_reached": None, "waypoints_total": None,
        "area_total_km2": None, "area_covered_km2": None, "coverage_pct": None,
        "targets_found": None, "targets_total": None, "degraded": None,
        "vehicles_active": None, "vehicles": [], "coverage": None, "coverage_reason": None,
        "reason": "no_runtime_plan_execution",
    }


def configured_coverage(scene: dict[str, Any] | None, map_version: str) -> tuple[Any, str | None, list | None]:
    area = os.environ.get("UAV_RUNTIME_COVERAGE_AREA_ID")
    footprint = os.environ.get("UAV_RUNTIME_COVERAGE_FOOTPRINT_M")
    if not area or not footprint:
        return None, "coverage_not_configured", None
    if not scene or scene.get("map_version") != map_version:
        return None, "coverage_map_mismatch", None
    try:
        radius = float(footprint)
        if not math.isfinite(radius) or radius <= 0:
            raise ValueError("invalid footprint")
        # Optional checkout-owned Simulation dependency; no patrol is started.
        from simulation.px4_gazebo.area_coverage import AreaCoverage
        provider = AreaCoverage(scene, area, footprint_radius_m=radius)
        polygon = next(item["polygon"] for item in scene["coverage_areas"] if item["area_id"] == area)
        return provider, None, deepcopy(polygon)
    except ImportError:
        return None, "coverage_provider_unavailable", None
    except (ValueError, TypeError, KeyError, OverflowError, StopIteration):
        return None, "coverage_configuration_invalid", None


class MissionProgress:
    """Wrap the existing executor without altering any action or success result."""

    def __init__(self, executor: Any, plan: Any, *, scene_id: str, map_version: str,
                 coverage: Any = None,
                 coverage_reason: str | None = None, coverage_polygon: list | None = None,
                 simulation_run_id: str | None = None, arrival_steps: list[dict] | None = None,
                 before_step: Callable[[Any], None] | None = None,
                 after_step: Callable[[Any, StepOutcome], StepOutcome] | None = None) -> None:
        self.executor = executor
        self.mission_id, self.run_id = plan.plan_id, uuid4().hex
        self.scene_id, self.map_version = scene_id, map_version
        self._lock = Lock()
        self._waypoints: dict[str, int] = {}
        self._reached: dict[str, set[str]] = {}
        self._waypoint_steps: dict[str, str] = {}
        self._counted_steps: set[str] = set()
        self.simulation_run_id = simulation_run_id
        self._expected_arrivals = ({row["step_id"]: deepcopy(row) for row in arrival_steps}
                                   if arrival_steps is not None else None)
        self._verified_arrivals: dict[str, dict] = {}
        self._used_receipts: set[str] = set()
        self._before_step = before_step
        self._after_step = after_step
        for step in plan.steps:
            if step.node_id:
                self._waypoints.setdefault(step.node_id, 0)
                self._reached.setdefault(step.node_id, set())
                if (step.action_type.strip().lower() == "goto"
                        and (self._expected_arrivals is None or step.step_id in self._expected_arrivals)):
                    self._waypoints[step.node_id] += 1
                    self._waypoint_steps[step.step_id] = step.node_id
        # Here "active" means assigned to the plan, not armed or airborne.
        self._active = set(self._waypoints)
        self._status = "running"
        self._degraded = False
        self._timestamp = self._now()
        self._coverage, self._coverage_reason = coverage, coverage_reason
        self._coverage_polygon = coverage_polygon
        self._last_samples: dict[str, tuple[int, int]] = {}

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def execute_step(self, step: Any) -> Any:
        if self._before_step is not None:
            try:
                self._before_step(step)
            except SitlPlanBlocked as exc:
                return StepOutcome(ok=False, node_id=step.node_id, action_type=step.action_type,
                                   failure_reason=exc.code, evidence=exc.detail)
        outcome = self.executor.execute_step(step)
        if self._after_step is not None:
            outcome = self._after_step(step, outcome)
        action, node = outcome.action_type, outcome.node_id
        with self._lock:
            if node in self._waypoints and node == step.node_id:
                raw = outcome.raw or {}
                if (outcome.ok and step.action_type.strip().lower() == "goto" and action == "goto"
                        and self._waypoint_steps.get(step.step_id) == node
                        and raw.get("result") == "pass"
                        and raw.get("arrival_observed") is True and step.step_id not in self._counted_steps):
                    if self._expected_arrivals is None or self._record_verified_arrival(step, raw):
                        self._counted_steps.add(step.step_id)
                        self._reached[node].add(step.step_id)
                        if self._coverage is not None:
                            self._observe_coverage(node, raw)
                if outcome.ok and raw.get("result") == "pass" and action in {"land", "return_home"}:
                    self._active.discard(node)
                    self._degraded |= action == "return_home"
            self._timestamp = self._now()
        return outcome

    def _record_verified_arrival(self, step: Any, raw: dict) -> bool:
        expected = (self._expected_arrivals or {}).get(step.step_id)
        if expected is None or step.step_id in self._verified_arrivals:
            return False
        node, action_id = step.node_id, raw.get("action_id")
        request = plan_step_identity(self.mission_id, step.step_id)
        arrival, calibration = raw.get("completion_evidence"), raw.get("arrival_calibration")
        if (not isinstance(action_id, str) or not action_id or action_id in self._used_receipts
                or raw.get("node_id") != node or expected["node_id"] != node
                or raw.get("lifecycle_status") != "succeeded"
                or any(raw.get(key) != request[key] for key in ("request_id", "trace_id"))
                or not isinstance(arrival, dict) or not isinstance(calibration, dict)
                or calibration.get("simulation_run_id") != self.simulation_run_id
                or calibration.get("scene_id") != self.scene_id or calibration.get("map_version") != self.map_version):
            return False
        sample = arrival.get("position_sample")
        cursor = arrival.get("start_sequence")
        if not isinstance(sample, dict) or type(cursor) is not int:
            return False
        sequence, epoch, stamp = (sample.get(key) for key in ("sequence", "position_epoch", "sample_timestamp"))
        if (type(sequence) is not int or sequence <= cursor or type(epoch) is not int
                or epoch != calibration.get("session_position_epoch") or not isinstance(stamp, str) or not stamp):
            return False
        offset = calibration.get("translation_scene_ned_m")
        directions = ("north", "east", "down")
        try:
            if not isinstance(offset, dict):
                return False
            local = position({axis: sample.get(direction) for axis, direction in zip(AXES, directions)}, "sample")
            translation = position({axis: offset.get(direction) for axis, direction in zip(AXES, directions)}, "offset")
        except SitlPlanBlocked:
            return False
        observed = {axis: local[axis] + translation[axis] for axis in AXES}
        target = expected["params"]
        error = math.dist(tuple(observed.values()), tuple(target[axis] for axis in AXES))
        tolerance = GotoRequest.from_json({"node_id": node, **target}).arrival_tolerance_m
        if not error <= tolerance:
            return False
        self._verified_arrivals[step.step_id] = {
            "status": "verified", "mission_id": self.mission_id, "run_id": self.run_id,
            "simulation_run_id": self.simulation_run_id, "scene_id": self.scene_id, "map_version": self.map_version,
            "step_id": step.step_id, "waypoint_id": expected["waypoint_id"], "node_id": node,
            "frame": "scene_ned", "position_m": observed, "target_position_m": deepcopy(target),
            "position_error_m": error, "arrival_tolerance_m": tolerance, "position_epoch": epoch,
            "position_sequence": sequence, "sample_timestamp": stamp, "action_id": action_id, **request,
        }
        self._used_receipts.add(action_id)
        return True

    def _observe_coverage(self, node: str, raw: dict[str, Any]) -> None:
        try:
            arrival = raw.get("completion_evidence") or {}
            sample = arrival.get("position_sample")
            calibration = raw.get("arrival_calibration")
            if not isinstance(sample, dict) or not isinstance(calibration, dict):
                return
            if (calibration.get("scene_id") != self.scene_id or calibration.get("map_version") != self.map_version
                    or calibration.get("session_position_epoch") != sample["position_epoch"]):
                return
            start = arrival.get("start_sequence")
            if type(start) is not int or sample["sequence"] <= start:
                return
            key = sample["position_epoch"], sample["sequence"]
            if key <= self._last_samples.get(node, (-1, -1)):
                return
            offset = calibration["translation_scene_ned_m"]
            self._coverage.observe(north_m=sample["north"] + offset["north"],
                                   east_m=sample["east"] + offset["east"])
            self._last_samples[node] = key
        except Exception:
            # Optional display evidence must not interrupt or reinterpret an action.
            self._coverage_reason = "coverage_observation_unavailable"

    def finish(self, result: str | None) -> None:
        with self._lock:
            self._status = result if result in {"completed", "failed", "blocked"} else "failed"
            self._active.clear()
            self._timestamp = self._now()

    def _coverage_report(self) -> dict[str, Any]:
        if self._coverage is None:
            return {}
        try:
            report = self._coverage.report(grid_cell_size_m=DISPLAY_GRID_CELL_SIZE_M)
        except (TypeError, ValueError, OverflowError):
            # Older Simulation checkouts and optional display failures must
            # not take the existing area metrics or mission progress away.
            try:
                report = self._coverage.report()
            except (TypeError, ValueError, OverflowError):
                return {}
        return {**report, "grid": report.get("grid")} if report else {}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            total = sum(self._waypoints.values())
            eligible = self._expected_arrivals is None or self._status in {"running", "completed"}
            reached = sum(map(len, self._reached.values())) if eligible else 0
            coverage = self._coverage_report()
            if coverage and self._coverage_polygon is not None:
                coverage = {**coverage, "polygon": deepcopy(self._coverage_polygon)}
            return {
                **unavailable_progress(), "status": self._status, "mission_id": self.mission_id,
                "run_id": self.run_id, "scene_id": self.scene_id, "map_version": self.map_version,
                "source_timestamp": self._timestamp, "reason": None,
                "completion_basis": "verified_waypoints" if total else None,
                "completion_pct": round(100 * reached / total, 2) if total else None,
                "waypoints_reached": reached, "waypoints_total": total,
                "vehicles_active": len(self._active), "degraded": self._degraded,
                "vehicles": [{"node_id": node, "active": node in self._active,
                              "waypoints_reached": len(self._reached[node]) if eligible else 0,
                              "waypoints_total": count}
                             for node, count in sorted(self._waypoints.items())],
                **({"simulation_run_id": self.simulation_run_id,
                    "waypoint_arrivals": deepcopy(list(self._verified_arrivals.values())) if eligible else []}
                   if self._expected_arrivals is not None else {}),
                "coverage": coverage or None, "coverage_reason": self._coverage_reason,
                "area_total_km2": coverage.get("area_total_km2"),
                "area_covered_km2": coverage.get("area_covered_km2"),
                "coverage_pct": coverage.get("completion_pct"),
            }
