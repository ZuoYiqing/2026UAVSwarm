"""SITL feature through the real HTTP dispatcher and Policy; network forbidden."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.message import Message
from hashlib import sha256
import json
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest

from simulation.px4_gazebo.scripts import verify_sitl_safety_approval as simulation_approval
from tests.integration.test_plan_execution_progress_fake import chain
from tests.unit.test_runtime_ground_completion import GROUND, publish_context
from uav_runtime.agent.executor import RealActionExecutor, StepOutcome
from uav_runtime.http import routes, server, sitl_mission
from uav_runtime.http.mission_progress import MissionProgress
from uav_runtime.http.sitl_mission import SitlFlightGuard, SitlMission
from uav_runtime.http.sitl_proposal import IDENTITY, LANDING_ENTRY_3D_FIELD, NODE_IDS, SitlPlanBlocked, compile_proposal


def point(north, east, down):
    return {"north_m": north, "east_m": east, "down_m": down}


def newer_source_timestamp(previous):
    # Fast Windows test cases can observe two calls to now() in the same tick.
    return max(datetime.now(timezone.utc), datetime.fromisoformat(previous) + timedelta(microseconds=10)).isoformat()


def candidate(request):
    current = request["context"]
    identity = {key: current[key] for key in IDENTITY}
    # Assignments intentionally differ from explicit execution order.
    order = ("UAV-02", "UAV-01", "UAV-03")
    assignments, waypoints = [], []
    for node in sorted(NODE_IDS):
        i = int(node[-1])
        goal, home = f"arrival-{i}", f"home-{i}"
        start_east = {"UAV-01": 0, "UAV-02": 8, "UAV-03": -8}[node]
        waypoints.extend([{"waypoint_id": goal, "position_m": point(-2 * i, start_east, -3)},
                          {"waypoint_id": home, "position_m": point(0, start_east, -3)}])
        assignments.append({
            "task_id": f"task-{node}", "node_id": node, "reason_code": "FAKE_ONLY",
            "actions": [
                {"action_type": "TAKEOFF", "altitude_m": 3},
                {"action_type": "GOTO", "waypoint_id": goal, "waypoint_role": "arrival"},
                {"action_type": "HOLD", "hold_s": 1},
                {"action_type": "GOTO", "waypoint_id": home, "waypoint_role": "transit"},
                {"action_type": "LAND"},
            ],
        })
    return {
        "proposal": {
            **identity, "schema_version": "0.2", "mission_id": "test-proposal", "status": "proposed",
            "candidate_id": "test-only-candidate", "execution_authorized": False,
            "execution_order": [f"task-{node}" for node in order],
            "assignments": assignments,
        },
        "context": {**identity, "waypoints": waypoints},
    }


@pytest.fixture
def session(chain, monkeypatch, tmp_path):
    # Use the in-process dispatch path actually used by the feature (rather
    # than replacing it with the legacy fake HTTP fixture's self-POST).
    monkeypatch.setattr(routes, "RealActionExecutor", RealActionExecutor)
    store, registry = chain.store, chain.registry
    east_by_node = {"UAV-01": 0, "UAV-02": 8, "UAV-03": -8}
    health = None
    for node in sorted(NODE_IDS):
        state = registry.get_vehicle(node).session
        state.connected = True
        state.connection = object()
        state.receive_owner_count = lambda: 1
        state.heartbeat_thread_alive = lambda: True
        state.fake_airborne = False
        state.fake_position = {"x_m": 0, "y_m": 0, "z_down_m": 0}
        state.fake_velocity = (0.0, 0.0, 0.0)
        state.fake_sample_at = datetime.now(timezone.utc)
        state.fake_renewal_pending = False
        state.fake_stall = False
        state.fake_sequence = 2
        state.fake_mode = (4, 3)
        state.fake_mode_commands = []
        state.command_lock = RLock()
        state.autonomous_state = lambda owner=state: {"fresh": True, "armed": owner.fake_airborne, "landed_fresh": True,
                                                      "landed_state": 2 if owner.fake_airborne else 1,
                                                      "mode": {"main_mode": owner.fake_mode[0], "sub_mode": owner.fake_mode[1]},
                                                      "heartbeat_sample": {"sequence": owner.fake_sequence, "age_ms": 0,
                                                          "source": {"system_id": owner.config.target_system,
                                                                     "component_id": owner.config.target_component}}}

        def set_mode(*, main_mode, sub_mode, timeout_s, confirm_timeout_s, parked_land_epoch, owner=state):
            assert not owner.fake_airborne and (main_mode, sub_mode) == (4, 3) and parked_land_epoch == owner._position_epoch
            owner.fake_mode_commands.append((main_mode, sub_mode))
            owner.fake_mode = (main_mode, sub_mode)
            owner.fake_sequence += 1
            return {"confirmed": True, "ack": {"result": 0},
                    "observed_main_mode": main_mode, "observed_sub_mode": sub_mode}

        state.set_mode = set_mode
        state._position_epoch = 0
        state.local_position_evidence = lambda owner=state: {
            "sample_timestamp": owner.fake_sample_at.isoformat(), "stale": False, "position_age_ms": 0,
            "position_sequence": owner.fake_sequence, "position_epoch": 0,
            "local_position": dict(owner.fake_position), "velocity_ned_mps": owner.fake_velocity,
        }
        state.telemetry_health_evidence = lambda system=int(node[-1]): {
            "heartbeat_fresh": True, "telemetry_fresh": True, "system_id": system, "component_id": 1,
        }
        calibration, health = publish_context(store, node_id=node)
        calibration["translation_scene_ned_m"]["east"] = east_by_node[node]
        store.update_coordinate_calibration(calibration)
    health.update(process_identity_valid=True, models=[{"node_id": node, "status": "ready"} for node in NODE_IDS],
                  ground_reference={**GROUND, "world_sha256_scheme": "sha256-lf-v1"})
    store.update_simulation_evidence(health)
    bind_simulation_producer(SimpleNamespace(store=store, health=health))
    initial_context = {
        "snapshot_id": "fixture-context", "simulation_run_id": health["run_id"],
        "safety_evidence_id": "test-only", "scene_id": health["scene_id"], "map_version": health["map_version"],
        "world_sha256": health["world_sha256"], "coordinate_frame": "scene_ned",
    }
    # This is a synthetic manifest, never copied into the repository or used against PX4.
    expected, _ = compile_proposal(candidate({"context": initial_context}), current=initial_context, plan_id="test")
    manifest = {
        "contract_version": "1.0", "approval_revision": 2, "status": "approved", "evidence_id": "test-only",
        "candidate_id": "test-only-candidate", "execution_authorized": False, "world_sha256_scheme": "sha256-lf-v1",
        "live_conditions": {
            "all_parked_3d_tolerance_m": 0.4, "landing_entry_max_horizontal_error_m": 0.3,
            "landing_entry_altitude_agl_m": [2, 4], "landing_surface_id": "ground_plane",
            "landing_ground_z_tolerance_m": 0.3, "landing_completion_max_3d_error_m": 0.4,
            "landing_min_fresh_ground_pose_samples": 3, "landing_min_ground_sample_span_s": 0.5,
            "max_pose_wall_time_gap_s": 1,
        },
        **{key: initial_context[key] for key in ("scene_id", "map_version", "coordinate_frame", "world_sha256")},
        "routes": [
            {"node_id": node, "task_id": f"task-{node}", "launch_position_m": point(0, east_by_node[node], 0),
             "launch_tolerance_m": 0.4, "landing_tolerance_m": 0.3,
             "steps": [{key: step[key] for key in ("action_type", "params", "waypoint_id", "waypoint_role") if key in step}
                       for step in expected["steps"] if step["node_id"] == node]}
            for node in ("UAV-02", "UAV-01", "UAV-03")
        ],
    }
    for row in manifest["routes"]:
        row["steps"][-2]["params"].update(arrival_tolerance_m=0.3, hold_s=2.0,
                                          max_horizontal_mps=0.15, max_vertical_mps=0.10)
    approval = tmp_path / "TEST_ONLY_simulation_approval.json"
    approval.write_text(json.dumps(manifest), encoding="utf-8")
    requests, clock = [], [100.0]

    def provider(request):
        requests.append(deepcopy(request))
        return candidate(request)

    def simulate_hover_sample_and_renewal(seconds):
        clock[0] += seconds
        for owner in registry.list_vehicles():
            state = owner.session
            if state.fake_stall or not state.fake_renewal_pending:
                continue
            started = state.fake_sample_at
            finished = max(datetime.now(timezone.utc), started + timedelta(microseconds=10))
            published = finished + timedelta(microseconds=10)
            calibration, status = store.coordinate_calibration(owner.config.node_id)
            assert status == "calibrated"
            calibration.update(
                calibration_version=f"{calibration['local_origin_id']}:{published.isoformat()}",
                source_timestamp=published.isoformat(),
                evidence={"capture_window": {"started_at": started.isoformat(), "finished_at": finished.isoformat()}},
            )
            store.update_coordinate_calibration(calibration)
            state.fake_sequence += 1
            state.fake_sample_at = published + timedelta(microseconds=10)
            state.fake_renewal_pending = False

    mission = SitlMission("http://127.0.0.1:1/api/algorithm/sitl-preview", approval, registry=registry, store=store,
                          provider=provider, clock=lambda: clock[0], sleep=simulate_hover_sample_and_renewal)
    monkeypatch.setattr(routes, "SITL_MISSION", mission)

    previous_takeoff = routes.Px4SitlBackend.execute_takeoff_action
    previous_land = routes.Px4SitlBackend.execute_land_action

    def takeoff(backend, **kwargs):
        out = previous_takeoff(backend, **kwargs)
        backend.session.fake_airborne = True
        backend.session.fake_position["z_down_m"] = -3
        return out

    def goto(backend, **kwargs):
        cursor = backend.session.fake_sequence
        out = chain.goto(backend, **kwargs)
        sample = out["completion_evidence"]["position_sample"]
        backend.session.fake_sequence += 5
        out["completion_evidence"]["start_sequence"] = cursor
        sample.update(down=kwargs["scene_down_m"], sequence=backend.session.fake_sequence,
                      sample_timestamp=datetime.now(timezone.utc).isoformat())
        backend.session.fake_position = {"x_m": sample["north"], "y_m": sample["east"], "z_down_m": sample["down"]}
        if "max_horizontal_mps" in kwargs:
            node = f"UAV-0{backend.session.config.target_system}"
            approved = next(row for row in manifest["routes"] if row["node_id"] == node)["steps"][-2]["params"]
            assert kwargs["altitude_tolerance_m"] == approved["arrival_tolerance_m"] and kwargs["hold_s"] == 2.0
            assert kwargs["max_horizontal_mps"] == 0.15 and kwargs["max_vertical_mps"] == 0.10
            sample["velocity_ned_mps"] = (0.0, 0.0, 0.0)
            out["completion_evidence"].update(settled=True, hold_s=2.0)
            out["restored"] = {"restored": True, "observed_main_mode": 4, "observed_sub_mode": 3,
                               "position_cursor": backend.session.fake_sequence + 1, "position_epoch": 0}
            backend.session.fake_sequence += 2
            backend.session.fake_sample_at = datetime.fromisoformat(sample["sample_timestamp"]) + timedelta(microseconds=10)
            backend.session.fake_renewal_pending = True
        return out

    def hold(backend, **kwargs):
        chain.capture()
        backend.session.calls.append("hold")
        return {"action": "hold_position", "held": True, "result": "pass", "completion_state": "succeeded",
                "completion_evidence": {"telemetry_state": "fresh", "completion_reached": True}}

    def land(backend, **kwargs):
        out = previous_land(backend, **kwargs)
        owner = backend.session
        owner.fake_airborne = False
        owner.fake_position["z_down_m"] = 0
        owner.fake_sequence += 6
        node = f"UAV-0{owner.config.target_system}"
        out["completion_evidence"].update(
            after_sequence=owner.fake_sequence - 6, position_sequence=owner.fake_sequence, position_epoch=0,
            position_sample_timestamp=datetime.now(timezone.utc).isoformat(), landed_state=1, position_fresh=True,
            ground_reference=kwargs["ground_reference"], ground_stable_samples=4, ground_stable_ms=510,
            ground_check={"on_scene_ground": True, "scene_position_ned_m": {"north": 0, "east": east_by_node[node], "down": 0}},
        )
        return out

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_takeoff_action", takeoff)
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", goto)
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_hold_position_action", hold)
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", land)
    return SimpleNamespace(**vars(chain), mission=mission, approval=approval, manifest=manifest, health=health,
                           initial_context=initial_context, requests=requests, clock=clock, goto_adapter=goto,
                           land_adapter=land)


def preview(**extra):
    return routes.dispatch("POST", "/api/plans/preview", body={"objective": "三机飞抵悬停后返回", **extra})


def execute(view, **overrides):
    return routes.dispatch("POST", "/api/plans/execute", body={
        "preview_id": view["preview_id"], "operator_id": "fake-operator", "decision": "approve", **overrides,
    })


def test_same_candidate_preview_confirmation_and_three_verified_arrivals(session, tmp_path):
    code, view = preview()
    assert code == 200 and view["result"] == "ready", view
    assert view["execution_authorized"] is False and view["plan_source"] == "algorithm"
    assert not session.captures and not session.store.recent_actions(limit=100)
    assert session.requests[0]["objective"] == "三机飞抵悬停后返回"
    live = session.requests[0]["context"]
    assert live["snapshot_id"] == view["snapshot_id"] and live["simulation_run_id"] == view["simulation_run_id"]
    assert live["fleet"][1]["spatial"]["position_m"] == point(0, 8, 0)
    steps = view["plan"]["steps"]
    assert len(steps) == 15
    assert [step["node_id"] for step in steps[::5]] == ["UAV-02", "UAV-01", "UAV-03"]
    query = f"plan_id={view['plan']['plan_id']}"
    assert routes.dispatch("GET", "/api/plans/execution", query=query)[0] == 404
    original_preview = deepcopy(view)
    # Changing the response object can't alter the retained server plan.
    steps[1]["params"]["north_m"] = -9000
    assert routes.dispatch("POST", "/api/plans/execute", body={
        "plan": view["plan"], "operator_id": "fake-operator", "decision": "approve",
    })[1]["failure_reason"] == "sitl_reviewed_preview_required"
    assert routes.dispatch("POST", "/api/actions/takeoff", body={"node_id": "UAV-02"})[0] == 403
    assert session.captures == []
    code, run = execute(view)
    assert code == 200 and run["result"] == "completed", run
    assert run["execution_scope"] == "sitl" and run["simulation_run_id"] == view["simulation_run_id"]
    assert run["plan"]["steps"][1]["params"]["north_m"] == -4
    assert len(run["step_outcomes"]) == 15
    assert all(row["evidence"]["sitl_landing"]["landed"] is True
               and row["evidence"]["sitl_landing"]["armed"] is False
               for row in run["step_outcomes"] if row["action_type"] == "land")
    progress = routes.mission_progress()
    assert progress["run_id"] == run["run_id"] and progress["mission_id"] == run["plan"]["plan_id"]
    assert progress["waypoints_total"] == progress["waypoints_reached"] == 3
    proof = progress["waypoint_arrivals"]
    assert [row["waypoint_id"] for row in proof] == ["arrival-2", "arrival-1", "arrival-3"]
    assert all(row["run_id"] == run["run_id"] and row["frame"] == "scene_ned" for row in proof)
    assert len({row["action_id"] for row in proof}) == 3
    assert all(session.registry.get_vehicle(node).session.calls == ["takeoff", "goto", "hold", "goto", "land"]
               for node in NODE_IDS)
    assert routes.dispatch("GET", "/api/plans/execution", query=query) == (200, run)
    (tmp_path / "producer-example.json").write_text(json.dumps({
        "scope": "synthetic_fixture_no_network_FAKE_not_flight_evidence",
        "algorithm_request": session.requests[0], "preview": original_preview,
        "execution_receipt": run, "mission_progress": progress,
    }, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    _, replay = execute(view)
    assert replay["idempotent_replay"] and replay["run_id"] == run["run_id"] and len(session.captures) == 15
    assert routes.mission_progress() == progress
    assert routes.dispatch("POST", "/api/plans/execute", body={
        "preview_id": view["preview_id"], "operator_id": "other-operator", "decision": "approve",
    })[0] == 409


def enable_single_vehicle_trial(session, *, round2=False):
    session.mission.single_vehicle_trial = "UAV-01"
    session.manifest["live_conditions"]["single_vehicle_trial_node_id"] = "UAV-01"
    session.manifest["routes"].sort(key=lambda route: route["node_id"])
    if round2:
        session.manifest["live_conditions"][LANDING_ENTRY_3D_FIELD] = 0.30
        session.manifest["routes"][0]["steps"][-2]["params"]["arrival_tolerance_m"] = 0.15
    session.approval.write_text(json.dumps(session.manifest), encoding="utf-8")
    provider = session.mission.provider

    def change_order(request):
        bundle = provider(request)
        bundle["proposal"]["execution_order"].sort()
        return bundle

    session.mission.provider = change_order


def test_approved_single_vehicle_trial_only_dispatches_uav01(session):
    enable_single_vehicle_trial(session)
    _, view = preview()
    assert view["result"] == "ready" and view["execution_authorized"] is False
    assert len(view["candidate"]["assignments"]) == 3
    assert view["plan"]["single_vehicle_trial_node_id"] == "UAV-01"
    assert len(view["plan"]["steps"]) == 5
    assert {step["node_id"] for step in view["plan"]["steps"]} == {"UAV-01"}
    assert not session.captures and not session.store.recent_actions(limit=100)

    _, run = execute(view)
    assert run["result"] == "completed" and run["single_vehicle_trial_node_id"] == "UAV-01", run
    assert len(run["step_outcomes"]) == len(session.captures) == 5
    assert run["waypoints_total"] == run["waypoints_reached"] == 1
    landing = run["step_outcomes"][-1]["evidence"]["sitl_landing"]
    assert landing["landed"] is True and landing["armed"] is False
    entry = landing["entry"]
    assert entry["position_sequence"] > entry["post_restore_position_cursor"]
    assert entry["speed_mps"] == {"horizontal": 0.0, "vertical": 0.0}
    renewal = entry["landing_calibration"]
    assert renewal["remaining_ms"] >= renewal["required_remaining_ms"] == 56000
    # 2026-12-06: 标定 TTL 从 60 s 提到 300 s 之后，悬停窗口内不再强制出现新
    # 续期。拿到新续期时校验采集窗口覆盖悬停；未拿到时要求用的仍是返台那一份
    # 标定（身份已由 calibration_matches_action_reference 核对）。
    if renewal["renewed_during_hover"]:
        assert renewal["capture_window"]["finished_at"] <= renewal["source_timestamp"] <= entry["sample_timestamp"]
    else:
        assert renewal["same_as_handoff"] is True
    assert run["step_outcomes"][-1]["evidence"]["sitl_calibration_at_takeoff"]["segment_id"] == (
        landing["calibration_at_completion"]["segment_id"])
    assert landing["calibration_at_completion"]["remaining_ms"] > 0
    for node in ("UAV-02", "UAV-03"):
        peer = session.registry.get_vehicle(node).session
        assert peer.calls == [] and peer.fake_airborne is False


def test_single_vehicle_trial_requires_approval_and_parked_peers(session):
    session.mission.single_vehicle_trial = "UAV-01"
    _, view = preview()
    assert view["failure_reason"] == "sitl_single_vehicle_trial_not_approved"
    enable_single_vehicle_trial(session)
    _, view = preview()
    assert view["result"] == "ready"
    session.registry.get_vehicle("UAV-03").session.fake_position["x_m"] = 0.5
    _, run = execute(view)
    assert run["failure_reason"] == "launch_position_outside_approval" and not session.captures


@pytest.mark.parametrize("horizontal,vertical,success", [(0.245, 0.0, True), (0.301, 0.0, False), (0.24, 0.2, False)])
def test_round2_return_settling_and_post_restore_limits_are_independent(session, monkeypatch,
                                                                      horizontal, vertical, success):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    assert view["plan"]["steps"][-2]["params"]["arrival_tolerance_m"] == 0.15
    assert view["plan"]["steps"][1]["params"] == {"north_m": -2, "east_m": 0, "down_m": -3}
    assert view["execution_authorized"] is False and not session.captures

    def goto(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if "max_horizontal_mps" in kwargs:
            # Drift after the tighter position/speed window and mode restore.
            backend.session.fake_position["x_m"] = horizontal
            backend.session.fake_position["z_down_m"] += vertical
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", goto)
    _, run = execute(view)
    if success:
        assert run["result"] == "completed", run
        entry = run["step_outcomes"][-1]["evidence"]["sitl_landing"]["entry"]
        assert entry["horizontal_error_m"] == pytest.approx(horizontal)
        assert entry["horizontal_limit_m"] == entry["return_3d_limit_m"] == 0.30
    else:
        assert run["failure_reason"] == "landing_entry_position_drift", run
        assert session.registry.get_vehicle("UAV-01").session.calls == ["takeoff", "goto", "hold", "goto"]


@pytest.mark.parametrize("limits_field,value", [
    (LANDING_ENTRY_3D_FIELD, 0.31), (LANDING_ENTRY_3D_FIELD, 0.10), ("single_vehicle_trial_node_id", "UAV-02"),
])
def test_round2_entry_limit_cannot_expand_original_envelope_or_change_trial_node(session, limits_field, value):
    enable_single_vehicle_trial(session, round2=True)
    session.manifest["live_conditions"][limits_field] = value
    session.approval.write_text(json.dumps(session.manifest), encoding="utf-8")
    _, view = preview()
    assert view["failure_reason"] in {"simulation_approval_invalid", "invalid_return_settling_parameters"}, view
    assert not session.captures


def test_round2_approval_cannot_be_used_for_full_fleet_execution(session):
    enable_single_vehicle_trial(session, round2=True)
    session.mission.single_vehicle_trial = None
    _, view = preview()
    assert view["failure_reason"] == "sitl_single_vehicle_trial_required", view
    assert not session.requests and not session.captures


def test_running_round2_scope_binds_expected_run_and_approval_digest(session):
    enable_single_vehicle_trial(session, round2=True)
    mission = SitlMission("http://127.0.0.1:1/api/algorithm/sitl-preview", session.approval,
                          registry=session.registry, store=session.store, provider=session.mission.provider,
                          expected_run_id=session.health["run_id"], single_vehicle_trial="UAV-01")
    assert mission.preview("fixture objective")["execution_authorized"] is False
    session.manifest["evidence_id"] = "different-approval"
    session.approval.write_text(json.dumps(session.manifest), encoding="utf-8")
    with pytest.raises(SitlPlanBlocked, match="simulation_approval_changed"):
        mission.preview("fixture objective")
    assert not session.captures


def test_l5_fleet_refusal_records_peer_samples_without_admitting_launch(session):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    parked = session.registry.get_vehicle("UAV-02").session
    parked.autonomous_state = lambda: {
        "fresh": False, "armed": False, "landed_fresh": True, "landed_state": 1,
        "heartbeat_sample": {"sequence": 12, "age_ms": 2050., "source": {"system_id": 2, "component_id": 1}},
        "landed_sample": {"sequence": 17, "age_ms": 100.},
    }
    _, run = execute(view)
    assert run["result"] == "blocked" and run["execution_authorized"] is False
    assert run["failure_reason"] == "fleet_not_ready" and not session.captures
    detail = run["step_outcomes"][0]["evidence"]
    assert run["detail"] == detail
    assert detail["reason_codes"] == ["fresh_disarmed_evidence_unavailable:UAV-02"]
    window = detail["preflight_wait"]
    assert window["waited_ms"] == window["budget_ms"] == 8000
    assert window["retry_count"] == 32
    observed = detail["peer_observations"]["UAV-02"]
    assert observed["heartbeat_sample"]["sequence"] == 12 and observed["heartbeat_sample"]["age_ms"] == 2050.
    assert observed["fresh"] is False and observed["armed"] is False and observed["landed_state"] == 1


def test_round2_preview_and_launch_each_wait_for_a_current_joint_snapshot(session):
    enable_single_vehicle_trial(session, round2=True)
    parked = session.registry.get_vehicle("UAV-02").session
    observed = parked.autonomous_state
    recover_at = [session.clock[0] + .75]

    def intermittent():
        state = observed()
        if session.clock[0] < recover_at[0]:
            return {**state, "fresh": False, "heartbeat_sample": {**state["heartbeat_sample"], "age_ms": 2500}}
        return {**state, "heartbeat_sample": {**state["heartbeat_sample"], "sequence": 99}}

    parked.autonomous_state = intermittent
    _, view = preview()
    assert view["result"] == "ready" and view["execution_authorized"] is False, view
    assert view["preflight_wait"]["waited_ms"] == 750
    assert view["preflight_wait"]["attempts"][0]["peer_observations"]["UAV-02"]["heartbeat_sample"]["age_ms"] == 2500
    assert not session.captures
    recover_at[0] = session.clock[0] + 1.25  # Preview is not evidence for launch.
    _, run = execute(view)
    assert run["result"] == "completed", run
    launch = run["step_outcomes"][0]["evidence"]["preflight_wait"]
    assert launch["phase"] == "before_takeoff" and launch["waited_ms"] == 1250 and launch["retry_count"] == 5
    assert launch["attempts"][-1]["reason_codes"] == []
    assert launch["attempts"][-1]["peer_observations"]["UAV-02"]["heartbeat_sample"]["sequence"] == 99


def test_round2_readiness_never_combines_nonoverlapping_parked_samples(session):
    enable_single_vehicle_trial(session, round2=True)
    start = session.clock[0]
    for i in (2, 3):
        owner = session.registry.get_vehicle(f"UAV-0{i}").session
        read = owner.autonomous_state
        owner.autonomous_state = lambda read=read, i=i: {
            **read(), "fresh": int((session.clock[0] - start) * 4) % 2 == i % 2,
        }
    _, view = preview()
    assert view["failure_reason"] == "fleet_not_ready" and view["detail"]["preflight_wait"]["waited_ms"] == 8000
    assert not session.requests and not session.captures


@pytest.mark.parametrize("blocked", ["armed", "busy", "old_landing_mode", "run_replaced"])
def test_round2_window_does_not_wait_through_hard_blockers(session, blocked):
    enable_single_vehicle_trial(session, round2=True)
    target = session.registry.get_vehicle("UAV-01").session
    parked = session.registry.get_vehicle("UAV-02").session
    if blocked == "armed":
        state = parked.autonomous_state
        parked.autonomous_state = lambda: {**state(), "armed": True, "fresh": False}
    elif blocked == "busy":
        session.registry.get_vehicle("UAV-02").runtime_state.active_action = "land"
    elif blocked == "old_landing_mode":
        target.fake_mode = (4, 6)
    else:
        state = parked.autonomous_state
        parked.autonomous_state = lambda: {**state(), "fresh": False}
        sleep = session.mission.sleep

        def replace_run(seconds):
            sleep(seconds)
            session.store.update_simulation_evidence({
                **session.health, "run_id": "other-run",
                "source_timestamp": newer_source_timestamp(session.health["source_timestamp"]),
            })

        session.mission.sleep = replace_run
    _, view = preview()
    expected = {"armed": "fleet_not_ready", "busy": "fleet_not_ready",
                "old_landing_mode": "sortie_standby_mode_required", "run_replaced": "simulation_run_changed"}
    assert view["failure_reason"] == expected[blocked] and not session.captures
    assert view["detail"]["preflight_wait"]["waited_ms"] == (250 if blocked == "run_replaced" else 0)


def test_round2_two_sorties_use_the_same_session_after_confirmed_standby(session, monkeypatch):
    enable_single_vehicle_trial(session, round2=True)
    owner = session.registry.get_vehicle("UAV-01").session

    def land_leaves_mode(backend, **kwargs):
        receipt = session.land_adapter(backend, **kwargs)
        owner.fake_mode = (4, 6)
        return receipt

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", land_leaves_mode)
    runs = []
    for _ in range(2):
        _, view = preview()
        assert view["execution_authorized"] is False
        _, run = execute(view)
        assert run["result"] == "completed" and len(run["step_outcomes"]) == 5, run
        assert run["simulation_run_id"] == session.health["run_id"]
        end = run["step_outcomes"][-1]["evidence"]
        assert end["sitl_landing"]["landed"] and end["sitl_landing"]["armed"] is False
        standby = end["post_landing_standby"]
        assert standby["next_sortie_ready"] and standby["mode_request_attempted"]
        assert standby["heartbeat_after"]["sequence"] > standby["heartbeat_before"]["sequence"]
        runs.append(run["run_id"])
    assert len(set(runs)) == 2
    assert owner.fake_mode_commands == [(4, 3), (4, 3)] and not owner.fake_airborne
    assert owner.calls == ["takeoff", "goto", "hold", "goto", "land"] * 2
    assert all(not session.registry.get_vehicle(n).session.calls for n in ("UAV-02", "UAV-03"))


@pytest.mark.parametrize("failed", ["ack_only", "armed_after_landing"])
def test_round2_does_not_report_ready_without_new_disarmed_standby_evidence(session, monkeypatch, failed):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    owner = session.registry.get_vehicle("UAV-01").session
    proof = SitlFlightGuard._verify_landing

    def alter_after_landing(guard, step, raw):
        result = proof(guard, step, raw)
        owner.fake_mode = (4, 6)
        if failed == "armed_after_landing":
            owner.fake_airborne = True
        return result

    def ack_without_heartbeat(**kwargs):
        owner.fake_mode_commands.append((kwargs["main_mode"], kwargs["sub_mode"]))
        return {"confirmed": True, "ack": {"result": 0}, "observed_main_mode": 4, "observed_sub_mode": 3}

    owner.set_mode = ack_without_heartbeat
    monkeypatch.setattr(SitlFlightGuard, "_verify_landing", alter_after_landing)
    _, run = execute(view)
    assert run["result"] == "failed", run
    evidence = run["step_outcomes"][-1]["evidence"]
    assert evidence["sitl_landing"]["status"] == "verified"
    assert not evidence["post_landing_standby"]["next_sortie_ready"]
    assert owner.fake_mode_commands == ([(4, 3)] if failed == "ack_only" else [])


def test_production_three_serial_approval_planner_and_calibration_scope_agree(session, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "algorithm_lab/mission_llm_poc/src"))
    from uavswarm_llm_lab.sitl_three_stations_http import OBJECTIVE, build_reference, propose

    raw = simulation_approval.verify(revision=2, three_serial_policy=True)
    pin = sha256(raw).hexdigest()
    assert pin == sitl_mission.THREE_SERIAL_APPROVAL_SHA256
    approval_path = tmp_path / "three_serial_policy.json"
    approval_path.write_bytes(raw)
    manifest = json.loads(raw)
    world = manifest["world_sha256"]
    health = {**session.health, "world_sha256": world,
              "ground_reference": {**session.health["ground_reference"], "world_sha256": world},
              "source_timestamp": newer_source_timestamp(session.health["source_timestamp"])}
    session.store.update_simulation_evidence(health)
    scene_path = Path(__file__).resolve().parents[2] / "scenarios/simple_recon_v0_1/scene.json"
    reference = build_reference(scene_path, scene_path.parent / "worlds/simple_recon_v0_1.sdf")
    mission = SitlMission("http://127.0.0.1:1/api/algorithm/sitl-preview", approval_path,
                          registry=session.registry, store=session.store, expected_run_id=health["run_id"],
                          provider=lambda body: propose(body, approved=manifest, reference=reference,
                                                       scene=session.registry.scene))
    monkeypatch.setattr(routes, "SITL_MISSION", mission)
    for node in sorted(NODE_IDS):
        calibration, _ = session.store.coordinate_calibration(node)
        calibration["context"]["origin"].update(ref_lat=1.0, ref_lon=2.0, ref_alt=0.0)
        fixed = {"world_sha256": world, "maximum_error_m": .035, "maximum_allowed_error_m": .040,
                 "authorization": {"scope": "sitl_uav01_round2", "approval_sha256": pin}}
        calibration.update(evidence={"fixed_translation": fixed}, valid_for_ms=300000)
        _, wrong = routes.dispatch("POST", "/api/coordinates/calibration", body=calibration)
        assert wrong["calibration"]["valid_for_ms"] == 60000
        fixed["authorization"]["scope"] = "sitl_three_serial_v1"
        calibration["source_timestamp"] = newer_source_timestamp(calibration["source_timestamp"])
        _, accepted = routes.dispatch("POST", "/api/coordinates/calibration", body=calibration)
        assert accepted["calibration"]["valid_for_ms"] == 300000
    code, view = routes.dispatch("POST", "/api/plans/preview", body={"objective": OBJECTIVE})
    assert code == 200 and view["result"] == "ready" and view["execution_authorized"] is False, view
    plan = view["plan"]
    assert plan["policy_provenance"]["policy_id"] == "simple_recon_three_serial_v1"
    assert "single_vehicle_trial_node_id" not in plan and len(plan["steps"]) == 15
    assert [row["node_id"] for row in plan["steps"][::5]] == ["UAV-01", "UAV-02", "UAV-03"]
    assert [row["params"]["arrival_tolerance_m"] for row in plan["steps"][3::5]] == [.15, .15, .15]
    assert not session.captures

    # Plan review must not keep working with a locally edited approved envelope.
    approval_path.write_bytes(raw + b"\n")
    with pytest.raises(SitlPlanBlocked, match="simulation_three_serial_approval_unrecognized"):
        mission.preview(OBJECTIVE)
    assert not session.captures


@pytest.mark.parametrize("block_first_standby", [False, True])
def test_three_serial_keeps_a_separate_continuity_proof_for_each_sortie(session, monkeypatch, block_first_standby):
    session.manifest.update(scope=sitl_mission.THREE_SERIAL_APPROVAL_SCOPE,
                            policy_provenance={"policy_id": sitl_mission.THREE_SERIAL_POLICY_ID})
    for row in session.manifest["routes"]:
        row["steps"][-2]["params"]["arrival_tolerance_m"] = .15
    raw = json.dumps(session.manifest).encode()
    session.approval.write_bytes(raw)
    monkeypatch.setattr(sitl_mission, "THREE_SERIAL_APPROVAL_SHA256", sha256(raw).hexdigest())
    mission = SitlMission("http://127.0.0.1:1/api/algorithm/sitl-preview", session.approval,
                          registry=session.registry, store=session.store, provider=session.mission.provider,
                          expected_run_id=session.health["run_id"], clock=session.mission.clock, sleep=session.mission.sleep)
    monkeypatch.setattr(routes, "SITL_MISSION", mission)
    launches = []
    fake_takeoff = routes.Px4SitlBackend.execute_takeoff_action

    def record_takeoff(backend, **kwargs):
        node = f"UAV-0{backend.session.config.target_system}"
        assert all(not handle.session.fake_airborne for handle in session.registry.list_vehicles())
        assert all(session.registry.get_vehicle(previous).session.fake_mode_commands == [(4, 3)] for previous in launches)
        launches.append(node)
        return fake_takeoff(backend, **kwargs)

    def leave_land_mode(backend, **kwargs):
        result = session.land_adapter(backend, **kwargs)
        backend.session.fake_mode = (4, 6)
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_takeoff_action", record_takeoff)
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", leave_land_mode)
    if block_first_standby:
        owner = session.registry.get_vehicle("UAV-02").session
        owner.set_mode = lambda **kwargs: {"confirmed": False, "ack": {"result": None, "timeout": True}}
    _, view = preview()
    assert view["execution_authorized"] is False
    _, run = execute(view)
    if block_first_standby:
        assert run["result"] == "failed" and run["failure_reason"] == "post_landing_standby_not_confirmed", run
        evidence = run["step_outcomes"][-1]["evidence"]
        assert len(run["step_outcomes"]) == 5 and launches == ["UAV-02"]
        assert evidence["sitl_landing"]["status"] == "verified"
        assert evidence["post_landing_standby"]["next_sortie_ready"] is False
        assert run["waypoints_reached"] == 0
        return
    assert run["result"] == "completed" and run["waypoints_reached"] == 3 and len(run["step_outcomes"]) == 15, run
    assert launches == ["UAV-02", "UAV-01", "UAV-03"]  # Explicit order of this synthetic candidate.
    segments = set()
    for row in run["step_outcomes"][4::5]:
        evidence = row["evidence"]
        landing = evidence["sitl_landing"]
        at_takeoff = evidence["sitl_calibration_at_takeoff"]
        assert at_takeoff["segment_id"] == landing["calibration_at_completion"]["segment_id"]
        assert landing["entry"]["return_3d_limit_m"] == .15
        assert evidence["post_landing_standby"]["next_sortie_ready"] is True
        segments.add(at_takeoff["segment_id"])
    assert len(segments) == 3


def shorten_fake_calibration_window(session, node):
    calibration, status = session.store.coordinate_calibration(node)
    assert status == "calibrated"
    session.store.update_coordinate_calibration({**calibration, "valid_for_ms": 10000})


def offset_store_monotonic(session, monkeypatch):
    offset = [0.0]
    monotonic = session.store._monotonic
    monkeypatch.setattr(session.store, "_monotonic", lambda: monotonic() + offset[0])
    return offset


def test_round2_same_source_replay_does_not_extend_continuity(session, monkeypatch):
    node = "UAV-01"
    shorter, status = session.store.coordinate_calibration(node)
    assert status == "calibrated"
    shorten_fake_calibration_window(session, node)
    offset = offset_store_monotonic(session, monkeypatch)
    old = session.store.managed_calibration_validity(shorter)
    offset[0] += 8.0
    session.store.update_coordinate_calibration({**shorter, "valid_for_ms": 60000})
    repeated = session.store.managed_calibration_validity(shorter)
    assert repeated["segment_id"] == old["segment_id"]
    assert 0 < repeated["remaining_ms"] <= 2000
    offset[0] += 3.0
    assert session.store.managed_calibration_validity(shorter) is None
    renew_calibration(session, node)
    restored = session.store.managed_calibration_validity(shorter)
    assert restored["segment_id"] != old["segment_id"]


@pytest.mark.parametrize("peer_recovery", ["renewed", "not_renewed", "outside_pad"])
def test_round2_waits_for_parked_peer_without_using_expired_transform(session, monkeypatch, peer_recovery):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    shorten_fake_calibration_window(session, "UAV-03")
    offset = offset_store_monotonic(session, monkeypatch)
    wait_calls = []
    old_sleep = session.mission.sleep
    active = session.registry.get_vehicle("UAV-01").session
    peer = session.registry.get_vehicle("UAV-03").session

    def goto(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if "max_horizontal_mps" in kwargs:
            offset[0] += 12
            assert session.store.ground_landing_context("UAV-03") is None
        return result

    def wait(seconds):
        assert active.calls == ["takeoff", "goto", "hold", "goto"] and not peer.calls
        old_sleep(seconds)
        wait_calls.append(seconds)
        if len(wait_calls) == 3 and peer_recovery != "not_renewed":
            calibration, status = session.store.coordinate_calibration("UAV-03")
            assert status == "stale"
            session.store.update_coordinate_calibration({
                **calibration, "calibration_version": "peer-renewed", "valid_for_ms": 60000,
                "source_timestamp": newer_source_timestamp(calibration["source_timestamp"]),
            })
            if peer_recovery == "outside_pad":
                peer.fake_position["x_m"] = 0.41

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", goto)
    session.mission.sleep = wait
    _, run = execute(view)
    assert len(wait_calls) >= 3 and not peer.calls
    evidence = run["step_outcomes"][-1]["evidence"]
    if peer_recovery == "renewed":
        assert run["result"] == "completed", run
        assert evidence["sitl_landing"]["entry"]["parked_peers_awaited"] == ["UAV-03"]
        assert active.calls[-1] == "land"
    elif peer_recovery == "outside_pad":
        assert run["failure_reason"] == "launch_position_outside_approval", run
        assert evidence["node_id"] == "UAV-03" and "land" not in active.calls
    else:
        assert run["failure_reason"] == "ground_reference_unavailable", run
        assert evidence["pending_parked_node_ids"] == ["UAV-03"]
        assert 20000 <= evidence["waited_ms"] <= 20100 and "land" not in active.calls


def test_round2_rejects_a_takeoff_to_land_calibration_gap_even_after_recovery(session, monkeypatch):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    shorten_fake_calibration_window(session, "UAV-01")
    offset = offset_store_monotonic(session, monkeypatch)

    def goto(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if "max_horizontal_mps" in kwargs:
            offset[0] += 12
            assert session.store.ground_landing_context("UAV-01") is None
            calibration, status = session.store.coordinate_calibration("UAV-01")
            assert status == "stale"
            session.store.update_coordinate_calibration({
                **calibration, "calibration_version": "active-after-gap", "valid_for_ms": 60000,
                "source_timestamp": newer_source_timestamp(calibration["source_timestamp"]),
            })
            assert session.store.ground_landing_context("UAV-01") is not None
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", goto)
    _, run = execute(view)
    assert run["failure_reason"] == "sitl_calibration_continuity_broken", run
    evidence = run["step_outcomes"][-1]["evidence"]
    assert evidence["takeoff_calibration"]["segment_id"] != evidence["current_calibration"]["segment_id"]
    assert session.registry.get_vehicle("UAV-01").session.calls == ["takeoff", "goto", "hold", "goto"]


def test_round2_failed_landing_retains_dispatch_evidence_without_touchdown_credit(session, monkeypatch):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()

    def land(backend, **kwargs):
        result = session.land_adapter(backend, **kwargs)
        renew_calibration(session, "UAV-01", change="expired")
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", land)
    _, run = execute(view)
    assert run["failure_reason"] == "ground_reference_changed_or_stale" and run["waypoints_reached"] == 0, run
    evidence = run["step_outcomes"][-1]["evidence"]
    assert evidence["sitl_landing_entry"]["landing_calibration"]["remaining_ms"] >= 56000
    assert "sitl_calibration_at_takeoff" in evidence and "sitl_landing" not in evidence


@pytest.mark.parametrize("changed,reason", [
    ("stale_health", "fresh_simulation_health_required"), ("world", "simulation_approval_scene_mismatch"),
    ("no_approval", "simulation_approval_unavailable"), ("stale_position", "current_calibrated_position_required"),
    ("airborne", "fleet_not_ready"), ("wrong_start", "launch_position_outside_approval"),
])
def test_preview_refuses_missing_or_mismatched_safety_evidence(session, changed, reason):
    if changed == "stale_health":
        session.store.update_simulation_evidence({**session.health, "source_timestamp": "2000-01-01T00:00:00Z"})
    elif changed == "world":
        session.approval.write_text(json.dumps({**session.manifest, "world_sha256": "b" * 64}), encoding="utf-8")
    elif changed == "no_approval":
        session.mission.safety_file = session.approval.with_name("not-present")
    else:
        state = session.registry.get_vehicle("UAV-03").session
        if changed == "stale_position":
            state.local_position_evidence = lambda: {"stale": True}
        elif changed == "airborne":
            state.autonomous_state = lambda: {"fresh": True, "armed": True}
        else:
            evidence = state.local_position_evidence()
            evidence["local_position"]["x_m"] += 4
            state.local_position_evidence = lambda: evidence
    _, view = preview()
    assert view["result"] == "blocked" and view["failure_reason"] == reason, view
    assert view["execution_authorized"] is False and view["plan"] is None
    assert session.requests == session.captures == []


@pytest.mark.parametrize("change,reason", [
    ("old_revision", "simulation_approval_revision_required"),
    ("missing_tolerance", "return_settling_parameters_required"),
    ("loose_tolerance", "invalid_return_settling_parameters"),
    ("loose_speed", "invalid_return_settling_parameters"),
    ("outbound_speed", "return_settling_only_before_land"),
])
def test_approved_return_limits_cannot_be_guessed_or_broadened(session, change, reason):
    steps = session.manifest["routes"][0]["steps"]
    if change == "old_revision":
        session.manifest.pop("approval_revision")
    elif change == "missing_tolerance":
        steps[-2]["params"].pop("arrival_tolerance_m")
    elif change == "loose_tolerance":
        steps[-2]["params"]["arrival_tolerance_m"] = 1.0
    elif change == "loose_speed":
        steps[-2]["params"]["max_vertical_mps"] = 0.20
    else:
        steps[1]["params"]["max_horizontal_mps"] = 0.15
    session.approval.write_text(json.dumps(session.manifest), encoding="utf-8")
    _, view = preview()
    assert view["failure_reason"] == reason and view["plan"] is None, view
    assert view["execution_authorized"] is False and not session.requests and not session.captures


@pytest.mark.parametrize("change,reason", [
    ("no_order", "explicit_execution_order_required"), ("no_altitude", "invalid_proposal_action_fields"),
    ("no_hold", "invalid_proposal_action_fields"), ("no_return_land", "complete_flight_sequence_required"),
    ("no_waypoint", "waypoint_not_found"), ("same_position", "three_distinct_arrival_waypoints_required"),
    ("scene_run", "proposal_identity_mismatch"), ("authority", "proposal_must_be_read_only"),
    ("camera", "action_endpoint_not_implemented"), ("payload", "action_not_supported"),
    ("changes_valid_geometry", "plan_not_approved_by_simulation"),
])
def test_proposal_changes_fail_closed(session, change, reason):
    provider = session.mission.provider

    def changed(request):
        bundle = provider(request)
        p, c = bundle["proposal"], bundle["context"]
        actions = p["assignments"][0]["actions"]
        if change == "no_order":
            p.pop("execution_order")
        elif change == "no_altitude":
            actions[0].pop("altitude_m")
        elif change == "no_hold":
            actions[2].pop("hold_s")
        elif change == "no_return_land":
            actions.pop()
        elif change == "no_waypoint":
            actions[1]["waypoint_id"] = "nonexistent"
        elif change == "scene_run":
            p["simulation_run_id"] = "wrong-run"
        elif change == "authority":
            p["execution_authorized"] = True
        elif change in {"camera", "payload"}:
            actions[2]["action_type"] = "CAMERA_CAPTURE" if change == "camera" else "DROP"
        elif change == "same_position":
            c["waypoints"][2]["position_m"] = dict(c["waypoints"][0]["position_m"])
        else:
            c["waypoints"][0]["position_m"]["north_m"] += 1
        return bundle

    session.mission.provider = changed
    _, view = preview()
    assert view["result"] == "blocked" and view["failure_reason"] == reason, view
    assert view["execution_authorized"] is False and view["plan"] is None and session.captures == []


@pytest.mark.parametrize("changed,reason", [
    ("expired", "sitl_preview_expired"), ("new_run", "simulation_run_changed"),
    ("revoked", "simulation_approval_invalid"), ("different_approval", "simulation_approval_changed"),
    ("reject", "operator_rejected"), ("busy", "sitl_mission_busy"),
])
def test_review_rechecked_before_first_adapter_call(session, changed, reason):
    _, view = preview()
    assert view["result"] == "ready"
    decision = "approve"
    if changed == "expired":
        session.clock[0] += view["approval_expires_in_s"]
    elif changed == "revoked":
        session.approval.write_text(json.dumps({**session.manifest, "status": "revoked"}), encoding="utf-8")
    elif changed == "different_approval":
        session.approval.write_text(json.dumps({**session.manifest, "evidence_id": "other"}), encoding="utf-8")
    elif changed == "new_run":
        session.store.update_simulation_evidence({
            **session.health, "run_id": "run-3",
            "source_timestamp": newer_source_timestamp(session.health["source_timestamp"]),
        })
    elif changed == "reject":
        decision = "reject"
    else:
        session.mission.execution_lock.acquire()
    try:
        _, result = execute(view, decision=decision)
    finally:
        if changed == "busy":
            session.mission.execution_lock.release()
    assert result["failure_reason"] == reason and result["step_outcomes"] == [], result
    assert not session.captures and not session.store.recent_actions(limit=100)


def test_failed_and_retired_run_never_contribute_progress(session, monkeypatch, tmp_path):
    _, view = preview()
    fail_node = session.registry.get_vehicle("UAV-01").session

    def fail_second(backend, **kwargs):
        if backend.session is fail_node:
            return {"action": "goto", "result": "fail", "arrival_observed": False,
                    "failure_reason": "arrival_timeout"}
        return session.goto_adapter(backend, **kwargs)

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", fail_second)
    _, result = execute(view)
    assert result["result"] == "failed", result
    assert max(row["waypoints_reached"] for row in session.captures) == 1
    assert result["waypoints_reached"] == 0 and result["waypoint_arrivals"] == []
    assert session.registry.get_vehicle("UAV-03").session.calls == []
    failed_progress = routes.mission_progress()
    session.store.update_simulation_evidence({
        **session.health, "run_id": "run-3",
        "source_timestamp": newer_source_timestamp(session.health["source_timestamp"]),
    })
    assert routes.mission_progress()["reason"] == "simulation_run_changed"
    assert routes.mission_progress()["waypoints_reached"] is None
    (tmp_path / "failed-and-retired-example.json").write_text(json.dumps({
        "scope": "synthetic_fixture_no_network_FAKE_not_flight_evidence", "preview": view,
        "execution_receipt": result, "failed_progress": failed_progress, "retired_progress": routes.mission_progress(),
    }, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def test_arrival_without_current_rx_sample_cannot_complete_mission(session, monkeypatch):
    _, view = preview()

    def without_sample(backend, **kwargs):
        out = session.goto_adapter(backend, **kwargs)
        if kwargs["scene_north_m"] != 0:
            out["completion_evidence"].pop("position_sample")
        return out

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", without_sample)
    _, result = execute(view)
    assert result["result"] == "failed" and result["failure_reason"] == "mission_arrival_evidence_incomplete"
    # An evidence projection failure doesn't prevent the approved LAND steps.
    assert all(row["ok"] for row in result["step_outcomes"])
    assert len(result["step_outcomes"]) == 15 and result["waypoints_reached"] == 0


def test_duplicate_arrival_receipt_from_another_step_never_counts(session, monkeypatch):
    _, view = preview()
    prior = routes._post_reviewed_sitl_step
    receipt_id = None

    def duplicate(url, body, timeout, *, guard):
        nonlocal receipt_id
        status, response = prior(url, body, timeout, guard=guard)
        if url.endswith("/goto") and body["north_m"] != 0:  # Only outward GOTO.
            if receipt_id is None:
                receipt_id = response["action_id"]
            else:
                response["action_id"] = receipt_id
        return status, response

    monkeypatch.setattr(routes, "_post_reviewed_sitl_step", duplicate)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == "mission_arrival_evidence_incomplete", run
    assert max(row["waypoints_reached"] for row in session.captures) == 1
    assert all(row["ok"] for row in run["step_outcomes"])


def test_passive_progress_deduplicates_reconstructed_step_records():
    steps = [SimpleNamespace(step_id=f"waypoint-{i}", action_type="goto", node_id=f"UAV-0{i}") for i in range(1, 4)]
    fake = SimpleNamespace(execute_step=lambda step: StepOutcome(
        ok=True, node_id=step.node_id, action_type="goto", raw={"result": "pass", "arrival_observed": True},
    ))
    progress = MissionProgress(fake, SimpleNamespace(plan_id="fixture", steps=steps), scene_id="scene", map_version="map")
    progress.execute_step(steps[0])
    progress.execute_step(deepcopy(steps[0]))
    progress.execute_step(SimpleNamespace(step_id="foreign-step", action_type="goto", node_id="UAV-02"))
    assert progress.snapshot()["waypoints_reached"] == 1 and progress.snapshot()["waypoints_total"] == 3


def test_previous_aircraft_rechecked_before_any_new_takeoff(session, monkeypatch):
    _, view = preview()
    previous = session.mission.recheck

    def drift_after_landing(review, *, launch_node=None):
        if launch_node == "UAV-01":
            session.registry.get_vehicle("UAV-02").session.fake_position["x_m"] += 0.41
        return previous(review, launch_node=launch_node)

    monkeypatch.setattr(session.mission, "recheck", drift_after_landing)
    _, run = execute(view)
    assert run["failure_reason"] == "launch_position_outside_approval"
    assert run["aborted_at_step"] == "UAV-01-01-takeoff"
    assert session.registry.get_vehicle("UAV-02").session.calls[-1] == "land"
    assert session.registry.get_vehicle("UAV-01").session.calls == []


def test_unconfigured_route_and_untrusted_connection_are_not_demo(session, monkeypatch):
    with pytest.raises(ValueError, match="loopback|127.0.0.1"):
        SitlMission("http://192.0.2.1:1000/api/algorithm/sitl-preview", session.approval,
                    registry=session.registry, store=session.store)
    session.registry.get_vehicle("UAV-01").config.endpoint = "serial:untrusted"
    with pytest.raises(SitlPlanBlocked, match="three_local_sitl_nodes_required"):
        SitlMission("http://127.0.0.1:1/api/algorithm/sitl-preview", session.approval,
                    registry=session.registry, store=session.store)
    _, view = preview()
    monkeypatch.setattr(routes, "SITL_MISSION", None)
    _, result = preview()
    assert result["failure_reason"] == "sitl_mission_not_configured"
    _, result = routes.dispatch("POST", "/api/plans/execute", body={
        "plan": view["plan"], "operator_id": "fake-operator", "decision": "approve",
    })
    assert result["failure_reason"] == "sitl_reviewed_preview_required" and session.captures == []


@pytest.mark.parametrize("failure,reason", [
    ("drift", "landing_entry_position_drift"),
    ("height", "landing_entry_position_drift"),
    ("old_return", "landing_entry_not_settled"),
    ("speed", "landing_entry_not_settled"),
    ("missing_speed", "landing_entry_not_settled"),
    ("nan_speed", "landing_entry_not_settled"),
    ("no_renewal", "landing_calibration_renewal_unavailable"),
    ("capture_before_hover", "landing_calibration_renewal_unavailable"),
    ("peer_drift", "launch_position_outside_approval"),
])
def test_landing_entry_uses_tighter_approved_evidence(session, monkeypatch, failure, reason):
    _, view = preview()

    def alter_final_goto(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if kwargs["scene_north_m"] == 0:
            if failure == "drift":
                backend.session.fake_position["x_m"] += 0.7  # Within generic GOTO tolerance, not descent column.
            elif failure == "height":
                backend.session.fake_position["z_down_m"] = -1
            elif failure == "old_return":
                backend.session.fake_sequence -= 1
                backend.session.fake_stall = True
            elif failure == "speed":
                backend.session.fake_velocity = (0.3, 0.0, 0.05)
            elif failure == "missing_speed":
                backend.session.fake_velocity = None
            elif failure == "nan_speed":
                backend.session.fake_velocity = (0, 0, float("nan"))
            elif failure == "no_renewal":
                backend.session.fake_stall = True
            elif failure == "capture_before_hover":
                backend.session.fake_stall = True
                calibration, _ = session.store.coordinate_calibration(f"UAV-0{backend.session.config.target_system}")
                finished = backend.session.fake_sample_at - timedelta(microseconds=10)
                session.store.update_coordinate_calibration({
                    **calibration, "calibration_version": "fresh-but-before-hover", "source_timestamp": finished.isoformat(),
                    "evidence": {"capture_window": {"started_at": (finished - timedelta(seconds=1)).isoformat(),
                                                    "finished_at": finished.isoformat()}},
                })
            else:
                session.registry.get_vehicle("UAV-01").session.fake_position["x_m"] += 0.41
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", alter_final_goto)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == reason, run
    assert session.registry.get_vehicle("UAV-02").session.calls == ["takeoff", "goto", "hold", "goto"]
    assert session.registry.get_vehicle("UAV-01").session.calls == []
    assert run["waypoints_reached"] == 0


def test_landing_accepts_valid_calibration_without_hover_renewal(session, monkeypatch):
    """2026-12-06: TTL=300 s 后，LAND 不再要求悬停窗口内出现新续期。

    标定内容是静态平移量，安全边界由 local_origin_id 绑定（身份一变立即失效）
    与 remaining_ms 预算（要覆盖下降和落地）共同保证；"采集窗口覆盖悬停"只是
    额外的强证据，不是必要条件。

    为什么必须放宽：真实单机试验里续期成功率很低，20 s 悬停窗口内几乎撞不上，
    旧规则让每一次 LAND 都以 landing_calibration_renewal_unavailable 结束 ——
    即使当时的标定还有 4 分钟有效期。
    """
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()

    def stall_final_goto(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if kwargs["scene_north_m"] == 0:
            backend.session.fake_stall = True
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", stall_final_goto)
    _, run = execute(view)
    assert run["result"] == "completed", run
    entry = run["step_outcomes"][-1]["evidence"]["sitl_landing"]["entry"]
    renewal = entry["landing_calibration"]
    assert renewal["renewed_during_hover"] is False
    assert renewal["same_as_handoff"] is True
    assert renewal["remaining_ms"] >= renewal["required_remaining_ms"] == 56000


def test_landing_rejects_calibration_without_enough_remaining_budget(session, monkeypatch):
    """安全网保留：标定剩余预算不足以覆盖下降和落地时必须拒绝。

    TTL 变长不等于可以无限旧 —— required_remaining_ms（56000 ms）仍是硬条件。
    """
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()

    def starve_budget(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if kwargs["scene_north_m"] == 0:
            backend.session.fake_stall = True
            node = f"UAV-0{backend.session.config.target_system}"
            calibration, status = session.store.coordinate_calibration(node)
            assert status == "calibrated"
            # 把声明 TTL 压到 56000：扣掉已用的 age 之后必然低于 required 预算。
            session.store.update_coordinate_calibration({**calibration, "valid_for_ms": 56000})
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", starve_budget)
    _, run = execute(view)
    assert run["result"] == "failed", run
    assert run["failure_reason"] == "landing_calibration_renewal_unavailable", run


def test_trial_reports_changed_version_outside_hover_without_mislabeling(session, monkeypatch):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    versions = []

    def renew_on_return(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if "max_horizontal_mps" in kwargs:
            backend.session.fake_stall = True
            versions.extend(renew_calibration(session, "UAV-01"))
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", renew_on_return)
    _, run = execute(view)
    assert run["result"] == "completed", run
    proof = run["step_outcomes"][-1]["evidence"]["sitl_landing_entry"]["landing_calibration"]
    assert proof["calibration_version"] == versions[1] != versions[0]
    assert proof["version_changed_from_handoff"] and not proof["capture_within_hover_window"]
    assert not proof["same_as_handoff"] and not proof["renewed_during_hover"]


@pytest.mark.parametrize("changed,reason", [
    ("removed_ground", "ground_reference_unavailable"),
    ("new_version", "ground_reference_changed_or_stale"),
    ("run_retired", "simulation_run_changed"),
    ("origin_epoch_reset", "ground_reference_unavailable"),
    ("position_drift", "landing_entry_position_drift"),
    ("parked_peer_outside_pad", "launch_position_outside_approval"),
])
def test_reviewed_landing_rechecks_before_adapter_dispatch(session, monkeypatch, changed, reason):
    enable_single_vehicle_trial(session, round2=True)
    _, view = preview()
    prepare = SitlFlightGuard._check_descent_entry

    def interrupt_after_prepare(guard, node):
        proof = prepare(guard, node)
        if changed == "new_version":
            renew_calibration(session, node)
        elif changed == "origin_epoch_reset":
            session.registry.get_vehicle(node).session._position_epoch += 1
        elif changed in {"position_drift", "parked_peer_outside_pad"}:
            drift_node = node if changed == "position_drift" else "UAV-03"
            owner = session.registry.get_vehicle(drift_node).session
            owner.fake_position["x_m"] += 0.41
        else:
            health = {**session.health, "source_timestamp": newer_source_timestamp(session.health["source_timestamp"])}
            if changed == "run_retired":
                health["run_id"] = "other-run"
            else:
                health.pop("ground_reference")
            session.store.update_simulation_evidence(health)
        return proof

    def unexpected_land(*args, **kwargs):
        pytest.fail("reviewed LAND must not enter the adapter after evidence was invalidated")

    monkeypatch.setattr(SitlFlightGuard, "_check_descent_entry", interrupt_after_prepare)
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", unexpected_land)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == reason, run
    evidence = run["step_outcomes"][-1]["evidence"]
    assert evidence["flight_command_sent"] is False
    assert "sitl_landing_entry" in evidence and "sitl_landing" not in evidence
    assert session.registry.get_vehicle("UAV-01").session.calls == ["takeoff", "goto", "hold", "goto"]


@pytest.mark.parametrize("failure", ["off_pad", "not_disarmed", "short_window", "old_sample"])
def test_off_pad_or_unverified_landing_stops_the_next_sortie(session, monkeypatch, failure):
    _, view = preview()

    def bad_landing(backend, **kwargs):
        result = session.land_adapter(backend, **kwargs)
        evidence = result["completion_evidence"]
        if failure == "off_pad":
            evidence["ground_check"]["scene_position_ned_m"]["north"] = 0.41
        elif failure == "not_disarmed":
            evidence["armed"] = True
        elif failure == "short_window":
            evidence["ground_stable_ms"] = 499
        else:
            evidence["position_sequence"] = evidence["after_sequence"]
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", bad_landing)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == "landing_pad_completion_unverified", run
    assert session.registry.get_vehicle("UAV-02").session.calls[-1] == "land"
    assert session.registry.get_vehicle("UAV-01").session.calls == []


def bind_simulation_producer(session):
    for node in sorted(NODE_IDS):
        calibration, status = session.store.coordinate_calibration(node)
        assert status == "calibrated"
        calibration.update(
            transform_version="ned-translation-1", evidence_source="gazebo_pose_and_px4_uorb_vehicle_local_position",
            context={"run_id": session.health["run_id"], "process_identity": {"run_id": session.health["run_id"],
                     "pid": int(node[-1])}, "origin": {"ref_timestamp": 4000, "xy_reset_counter": 0,
                     "z_reset_counter": 0}, "model_id": int(node[-1])},
        )
        session.store.update_coordinate_calibration(calibration)


def renew_calibration(session, node, *, change=None):
    current, status = session.store.coordinate_calibration(node)
    assert status == "calibrated"
    stamp = max(datetime.now(timezone.utc), datetime.fromisoformat(current["source_timestamp"]) + timedelta(microseconds=10))
    renewal = deepcopy(current)
    renewal["calibration_version"] = f"{current['local_origin_id']}:{stamp.isoformat()}"
    if change != "replay":
        renewal["source_timestamp"] = stamp.isoformat()
    if change == "expired":
        renewal["calibration_version"] = current["calibration_version"]
        renewal["source_timestamp"] = (stamp - timedelta(seconds=61)).isoformat()
    elif change in {"translation", "transient"}:
        renewal["translation_scene_ned_m"]["north"] += 0.001
    elif change == "origin":
        renewal["context"]["origin"]["xy_reset_counter"] += 1
        renewal["local_origin_id"] += "-reset"
    elif change == "epoch":
        session.registry.get_vehicle(node).session._position_epoch += 1
    elif change == "map":
        renewal["map_version"] = "other-map"
    elif change == "world":
        renewal["world_sha256"] = "c" * 64
    public = session.store.update_coordinate_calibration(renewal)
    assert "_geometry_generation" not in public
    if change == "transient":
        session.store.update_coordinate_calibration(current)
    return current["calibration_version"], renewal["calibration_version"]


def test_fresh_identical_geometry_renewal_during_goto_and_land(session, monkeypatch):
    bind_simulation_producer(session)
    _, view = preview()
    assert view["result"] == "ready", view
    used_and_renewed = []

    def during(gateway_action):
        def perform(backend, **kwargs):
            result = gateway_action(backend, **kwargs)
            used_and_renewed.append(renew_calibration(session, f"UAV-0{backend.session.config.target_system}"))
            return result
        return perform

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", during(session.goto_adapter))
    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", during(session.land_adapter))
    _, run = execute(view)
    assert run["result"] == "completed" and run["waypoints_reached"] == 3, run
    assert len(used_and_renewed) == 9 and all(previous != renewed for previous, renewed in used_and_renewed)
    assert len([row for row in run["step_outcomes"] if row["evidence"].get("sitl_landing")]) == 3


@pytest.mark.parametrize("change", ["translation", "origin", "epoch", "map", "world", "replay", "expired", "transient"])
def test_return_goto_renewal_cannot_hide_real_reference_change(session, monkeypatch, change):
    bind_simulation_producer(session)
    _, view = preview()

    def changed_return(backend, **kwargs):
        result = session.goto_adapter(backend, **kwargs)
        if kwargs["scene_north_m"] == 0:
            renew_calibration(session, f"UAV-0{backend.session.config.target_system}", change=change)
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_goto_action", changed_return)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == "verified_return_sample_required", run
    assert run["aborted_at_step"] == "UAV-02-05-land"
    assert session.registry.get_vehicle("UAV-02").session.calls[-1] == "goto"
    assert not session.registry.get_vehicle("UAV-01").session.calls


def test_land_renewal_with_changed_geometry_is_not_landing_success(session, monkeypatch):
    bind_simulation_producer(session)
    _, view = preview()

    def changed_land(backend, **kwargs):
        result = session.land_adapter(backend, **kwargs)
        renew_calibration(session, f"UAV-0{backend.session.config.target_system}", change="translation")
        return result

    monkeypatch.setattr(routes.Px4SitlBackend, "execute_land_action", changed_land)
    _, run = execute(view)
    assert run["result"] == "failed" and run["failure_reason"] == "ground_reference_changed_or_stale", run
    assert session.registry.get_vehicle("UAV-02").session.calls[-1] == "land"
    assert not session.registry.get_vehicle("UAV-01").session.calls


@pytest.mark.parametrize("host,origin,content_type,code", [
    ("localhost:8765", "http://localhost:5179", "application/json", 403),
    ("bogus.invalid:8765", "http://localhost:5178", "application/json", 403),
    ("localhost:8765", "http://localhost:5178", "text/plain", 415),
    ("localhost:8765", "http://localhost:5178", "application/json", 200),
])
def test_sitl_http_guard_requires_local_console_and_json(host, origin, content_type, code):
    handler = object.__new__(server.RuntimeHttpBridgeHandler)
    handler.path, handler.command = "/api/plans/preview", "POST"
    handler.client_address = ("127.0.0.1", 0)
    handler.server = SimpleNamespace(server_port=8765)
    handler.headers = Message()
    for key, value in {"Host": host, "Origin": origin, "Content-Type": content_type, "Content-Length": "38"}.items():
        handler.headers.add_header(key, value)
    response = []
    handler._send_json = lambda status, body: response.append((status, body))
    handler._read_json_body = (lambda: {"objective": "preview"}) if code == 200 else (
        lambda: pytest.fail("A refused request must not read or dispatch the body"))
    handler._handle_json_request()
    assert response[0][0] == code and response[0][1]["execution_authorized"] is False
