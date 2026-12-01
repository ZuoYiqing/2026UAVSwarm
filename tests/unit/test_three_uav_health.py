"""Unit tests for machine-readable three-UAV simulator health evidence."""
from __future__ import annotations

import json
import copy
import hashlib
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

HARNESS_DIR = Path("simulation/px4_gazebo").resolve()
sys.path.insert(0, str(HARNESS_DIR))

import harness  # noqa: E402
import health  # noqa: E402
import ground_reference  # noqa: E402
from simulation.px4_gazebo.scripts import health_three_uav  # noqa: E402


MANIFEST_PATH = HARNESS_DIR / "config" / "three_uav_sitl.json"
RUN_ID = "health-run-001"
NOW_S = 1_800_000_000.0


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _state(manifest: dict[str, Any]) -> dict[str, Any]:
    processes = []
    for index, vehicle in enumerate(manifest["vehicles"], start=1):
        pid = 5000 + index
        cwd = str((harness.RUNTIME_ROOT / vehicle["node_id"]).resolve())
        identity = harness.ProcessIdentity(
            pid=pid,
            pgid=pid,
            proc_start_time_ticks=100_000 + index,
            executable="/opt/px4/bin/px4",
            cmdline=("/opt/px4/bin/px4", "-i", str(index - 1)),
            cwd=cwd,
            run_id=RUN_ID,
        )
        processes.append(
            {
                "kind": "px4",
                "node_id": vehicle["node_id"],
                "pid": pid,
                "pgid": pid,
                "run_id": RUN_ID,
                "runtime_dir": cwd,
                "process_identity": identity.to_dict(),
            }
        )
    server = copy.deepcopy(processes[0])
    server.update(kind="gazebo", pid=5500)
    server["process_identity"].update(pid=5500, executable="/usr/bin/ruby",
                                    cmdline=["gz", "sim", "simple_recon_v0_1.sdf"])
    world_path = harness.resolve_repo_path(str(manifest["world_path"])).resolve()
    world_bytes = world_path.read_bytes()
    return {
        "version": "1.2", "run_id": RUN_ID, "processes": processes,
        "gazebo_processes": [server], "world_name": manifest["world_name"],
        "world_path": str(world_path),
        "world_sha256": hashlib.sha256(harness.canonical_world_bytes(world_bytes)).hexdigest(),
        "world_sha256_scheme": harness.WORLD_SHA256_SCHEME,
        "world_file_sha256": hashlib.sha256(world_bytes).hexdigest(),
    }


def _identity_reader(state: dict[str, Any]):  # type: ignore[no-untyped-def]
    identities = {
        int(row["pid"]): harness.ProcessIdentity.from_dict(row["process_identity"])
        for row in state["processes"] + state.get("gazebo_processes", [])
    }

    def read(pid: int) -> harness.ProcessIdentityReadResult:
        return harness.ProcessIdentityReadResult(
            code=harness.IDENTITY_OBSERVED,
            identity=identities[pid],
        )

    return read


def _mavlink_probe(manifest: dict[str, Any]):  # type: ignore[no-untyped-def]
    by_endpoint = {
        vehicle["command_endpoint"]: vehicle for vehicle in manifest["vehicles"]
    }

    def probe(endpoint: str, timeout_s: float, stability_window_s: float) -> dict[str, Any]:
        del timeout_s
        vehicle = by_endpoint[endpoint]
        return {
            "heartbeat_fresh": True,
            "telemetry_fresh": True,
            "observed_system_ids": [vehicle["system_id"]],
            "observed_component_ids": [vehicle["component_id"]],
            "last_seen": "2026-08-16T00:00:00+00:00",
            "heartbeat_timestamp": _stamp(NOW_S), "position_timestamp": _stamp(NOW_S),
            "reason": "ok",
            "evidence": {
                "heartbeat_count": 12,
                "heartbeat_span_s": stability_window_s,
                "local_position_ned_count": 100,
            },
        }

    return probe


def _runtime_telemetry(manifest: dict[str, Any], *, epoch: float = NOW_S) -> dict[str, Any]:
    now = _stamp(epoch)
    return {
        "contract_version": "1.0",
        "scene_id": manifest["scene_id"], "run_id": RUN_ID,
        "source_timestamp": now, "valid_for_ms": 5000,
        "vehicles": [
            {
                "node_id": vehicle["node_id"],
                "system_id": vehicle["system_id"],
                "component_id": vehicle["component_id"],
                "endpoint": vehicle["command_endpoint"],
                "heartbeat_timestamp": now, "position_timestamp": now,
                "heartbeat_fresh": True,
                "telemetry_fresh": True,
                "last_seen": now,
                "reason": "ok",
                "status": "connected",
            }
            for vehicle in manifest["vehicles"]
        ],
    }


def _collect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str = "standalone",
    runtime_telemetry: dict[str, Any] | None = None,
    runtime_telemetry_provider=None,
    now_provider=lambda: NOW_S,
    mavlink_probe=None,  # type: ignore[no-untyped-def]
    identity_reader=None,  # type: ignore[no-untyped-def]
    overrides=None,
    state_overrides=None,
    manifest=None,
) -> dict[str, Any]:
    if manifest is None:
        manifest = harness.load_manifest(MANIFEST_PATH)
    state = _state(manifest)
    state.update(state_overrides or {})
    state_path = tmp_path / "harness_state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(harness, "STATE_PATH", state_path)
    return health.collect_health(
        manifest,
        timeout_s=0.1,
        stability_window_s=10.0,
        mode=mode,
        runtime_telemetry=runtime_telemetry,
        runtime_telemetry_provider=runtime_telemetry_provider,
        now_provider=now_provider,
        mavlink_probe=mavlink_probe or _mavlink_probe(manifest),
        clock_probe=(overrides or {}).get("clock_probe", lambda world, timeout, **kwargs: {
            "clock_advancing": True,
            "reason": "ok",
            "evidence": {"world": world, "timeout": timeout},
        }),
        model_probe=(overrides or {}).get("model_probe", lambda: {"x500_0", "x500_1", "x500_2"}),
        world_probe=(overrides or {}).get("world_probe", lambda: ["simple_recon_v0_1"]),
        identity_reader=identity_reader or _identity_reader(state),
    )


def test_health_requires_clock_models_identity_and_continuous_three_node_streams(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _collect(tmp_path, monkeypatch)

    assert payload["status"] == "ready"
    assert payload["mode"] == "standalone"
    assert payload["server_running"] is True
    assert payload["clock_advancing"] is True
    assert payload["world"] == "simple_recon_v0_1"
    assert payload["unique_system_ids"] is True
    assert [row["system_id"] for row in payload["vehicles"]] == [1, 2, 3]
    assert all(row["heartbeat_fresh"] for row in payload["vehicles"])
    assert all(row["telemetry_fresh"] for row in payload["vehicles"])
    assert all(row["process_identity_valid"] for row in payload["vehicles"])


def test_model_probe_runs_alongside_mavlink_probes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    base_probe = _mavlink_probe(manifest)
    model_started = threading.Event()

    def model_probe() -> set[str]:
        model_started.set()
        return {"x500_0", "x500_1", "x500_2"}

    def mavlink_probe(endpoint: str, timeout_s: float, stability_window_s: float) -> dict[str, Any]:
        assert model_started.wait(1.0), "pose sampling must start before MAVLink evidence expires"
        return base_probe(endpoint, timeout_s, stability_window_s)

    payload = _collect(
        tmp_path,
        monkeypatch,
        mavlink_probe=mavlink_probe,
        overrides={"model_probe": model_probe},
    )
    assert payload["status"] == "ready"


def test_integrated_health_uses_runtime_telemetry_without_binding_mavlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)

    def forbidden_probe(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("integrated health must not open a MAVLink endpoint")

    payload = _collect(
        tmp_path,
        monkeypatch,
        mode="integrated",
        runtime_telemetry=_runtime_telemetry(manifest),
        mavlink_probe=forbidden_probe,
    )

    assert payload["status"] == "ready"
    assert payload["mode"] == "integrated"
    assert payload["evidence"]["telemetry_source"] == "runtime"
    assert payload["evidence"]["runtime_telemetry_contract_version"] == "1.0"
    assert all(
        row["evidence"]["telemetry_source"] == "runtime"
        and row["evidence"]["telemetry"]["source"] == "runtime"
        for row in payload["vehicles"]
    )


def test_integrated_health_reads_world_before_live_evidence(tmp_path, monkeypatch):
    manifest = harness.load_manifest(MANIFEST_PATH)
    now = NOW_S
    original_reference = health.from_managed_world

    def slow_world(*args, **kwargs):
        nonlocal now
        now += 7
        return original_reference(*args, **kwargs)

    monkeypatch.setattr(health, "from_managed_world", slow_world)
    result = _collect(
        tmp_path, monkeypatch, mode="integrated", manifest=manifest,
        runtime_telemetry=_runtime_telemetry(manifest),
        runtime_telemetry_provider=lambda: _runtime_telemetry(manifest, epoch=now),
        now_provider=lambda: now,
        overrides={"clock_probe": lambda *args, **kwargs: {
            "clock_advancing": True, "source_timestamp": _stamp(now),
        }},
    )

    assert result["status"] == "ready"
    assert result["source_timestamp"] == _stamp(NOW_S + 7)
    assert result["checked_at"] == _stamp(NOW_S + 7)
    assert result["evidence"]["evidence_age_ms"] == 0
    assert result["evidence"]["ground_reference_status"] == "available"


@pytest.mark.parametrize(("age_ms", "ready"), [(15000, True), (15001, False)])
def test_integrated_health_clock_evidence_expires(tmp_path, monkeypatch, age_ms, ready):
    manifest = harness.load_manifest(MANIFEST_PATH)
    result = _collect(
        tmp_path, monkeypatch, mode="integrated", runtime_telemetry=_runtime_telemetry(manifest),
        overrides={"clock_probe": lambda *_a, **_kw: {
            "clock_advancing": True, "source_timestamp": _stamp(NOW_S - age_ms / 1000)
        }},
    )
    assert result["ready"] is ready
    assert result["evidence"]["evidence_fresh"] is ready
    assert ("ground_reference" in result["runtime_evidence"]) is ready


@pytest.mark.parametrize(("position_age", "ready"), [(1.5, True), (1.501, False)])
def test_integrated_health_keeps_position_age_boundary(tmp_path, monkeypatch, position_age, ready):
    manifest = harness.load_manifest(MANIFEST_PATH)
    telemetry = _runtime_telemetry(manifest)
    telemetry["vehicles"][1]["position_timestamp"] = _stamp(NOW_S - position_age)
    result = _collect(tmp_path, monkeypatch, mode="integrated", runtime_telemetry=telemetry)

    assert result["ready"] is ready
    assert result["simulation_status"] == "ready"
    row = result["vehicles"][1]
    assert row["heartbeat_fresh"] is True
    assert row["telemetry_fresh"] is ready
    assert row["evidence"]["telemetry"]["last_telemetry_age_s"] == position_age


def test_integrated_health_withholds_ground_reference_if_world_changes_during_probe(tmp_path, monkeypatch):
    manifest = harness.load_manifest(MANIFEST_PATH)
    path = tmp_path / "world.sdf"
    original = harness.resolve_repo_path(str(manifest["world_path"])).read_bytes()
    path.write_bytes(original)
    manifest["world_path"] = str(path)

    def change_world():
        path.write_bytes(original + b"\n")
        return {row["gazebo_model_name"] for row in manifest["vehicles"]}

    result = _collect(
        tmp_path, monkeypatch, mode="integrated", manifest=manifest,
        runtime_telemetry=_runtime_telemetry(manifest), overrides={"model_probe": change_world},
    )
    assert result["simulation_status"] == "ready"
    assert "ground_reference" not in result["runtime_evidence"]
    assert "ground_reference_world_changed_during_probe" in result["evidence"]["ground_reference_status"]


def test_integrated_health_publishes_only_known_ground_collision_geometry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    payload = _collect(
        tmp_path, monkeypatch, mode="integrated",
        runtime_telemetry=_runtime_telemetry(manifest),
        mavlink_probe=lambda *args: pytest.fail("integrated health opened MAVLink"),
    )
    expected = json.loads(Path(
        "docs/simulation/fixtures/ground_reference_simple_recon_v0_1.json"
    ).read_text(encoding="utf-8"))
    assert payload["runtime_evidence"]["ground_reference"] == expected
    assert payload["world_sha256"] == expected["world_sha256"]
    assert payload["runtime_evidence"]["world_sha256"] == expected["world_sha256"]
    assert payload["evidence"]["ground_reference_status"] == "available"
    assert "valid_for_ms" not in expected
    assert payload["runtime_evidence"]["valid_for_ms"] == payload["valid_for_ms"] == 15000


@pytest.mark.parametrize("startup_hash", [None, "0" * 64])
def test_integrated_health_omits_ground_without_matching_startup_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, startup_hash: str | None,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    payload = _collect(
        tmp_path, monkeypatch, mode="integrated",
        runtime_telemetry=_runtime_telemetry(manifest),
        state_overrides={"world_sha256": startup_hash},
    )
    assert payload["simulation_status"] == "ready"
    assert "ground_reference" not in payload["runtime_evidence"]
    assert "ground_reference_run_world_hash_mismatch" in payload["evidence"]["ground_reference_status"]


def test_ground_reference_same_across_lf_and_crlf_checkouts(tmp_path: Path) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    original = harness.resolve_repo_path(str(manifest["world_path"])).read_bytes()
    canonical = harness.canonical_world_bytes(original)
    expected = json.loads(Path(
        "docs/simulation/fixtures/ground_reference_simple_recon_v0_1.json"
    ).read_text(encoding="utf-8"))
    for line_ending in (b"\n", b"\r\n"):
        world_path = tmp_path / ("lf.sdf" if line_ending == b"\n" else "crlf.sdf")
        world_path.write_bytes(canonical.replace(b"\n", line_ending))
        variant = {**manifest, "world_path": str(world_path)}
        assert ground_reference.from_managed_world(variant, _state(variant)) == expected


def test_ground_reference_rejects_raw_file_change_after_start(tmp_path: Path) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    canonical = harness.canonical_world_bytes(
        harness.resolve_repo_path(str(manifest["world_path"])).read_bytes()
    )
    world_path = tmp_path / "world.sdf"
    world_path.write_bytes(canonical)
    manifest["world_path"] = str(world_path)
    state = _state(manifest)
    ground_reference.from_managed_world(manifest, state)
    world_path.write_bytes(canonical.replace(b"\n", b"\r\n"))
    with pytest.raises(ValueError, match="ground_reference_run_world_file_hash_mismatch"):
        ground_reference.from_managed_world(manifest, state)


def test_ground_reference_caches_digests_and_detects_same_mtime_replacement(tmp_path, monkeypatch):
    manifest = harness.load_manifest(MANIFEST_PATH)
    path = tmp_path / "world.sdf"
    original = harness.resolve_repo_path(str(manifest["world_path"])).read_bytes()
    path.write_bytes(original)
    # DrvFs can truncate utime to whole seconds. Pin both files to an exact second.
    mtime_ns = 1_700_000_000_000_000_000
    os.utime(path, ns=(mtime_ns, mtime_ns))
    manifest["world_path"] = str(path)
    state = _state(manifest)
    real_open, real_hash = Path.open, hashlib.sha256
    reads, hashes = [], []

    def track_open(file, *args, **kwargs):
        if file == path.resolve():
            reads.append(file)
        return real_open(file, *args, **kwargs)

    def track_hash(data):
        hashes.append(data)
        return real_hash(data)

    monkeypatch.setattr(Path, "open", track_open)
    monkeypatch.setattr(hashlib, "sha256", track_hash)
    first = ground_reference.from_managed_world(manifest, state)
    first["xy_bounds_m"]["north_min_m"] = -1
    second = ground_reference.from_managed_world(manifest, state)
    assert second["xy_bounds_m"]["north_min_m"] == -1000
    assert len(reads) == 1 and len(hashes) == 2
    with pytest.raises(ValueError, match="ground_reference_run_world_hash_mismatch"):
        ground_reference.from_managed_world(manifest, {**state, "world_sha256": "0" * 64})
    assert len(reads) == 1 and len(hashes) == 2

    replacement = tmp_path / "replacement.sdf"
    changed = original.replace(b"<size>2000 2000</size>", b"<size>2100 2000</size>", 1)
    assert changed != original and len(changed) == len(original)
    replacement.write_bytes(changed)
    os.utime(replacement, ns=(mtime_ns, mtime_ns))
    replacement.replace(path)
    assert path.stat().st_mtime_ns == mtime_ns
    with pytest.raises(ValueError, match="ground_reference_run_world_file_hash_mismatch"):
        ground_reference.from_managed_world(manifest, state)
    assert len(reads) == 2 and len(hashes) == 4


@pytest.mark.parametrize("replacement", [
    "<normal>0 1 0</normal>",
    '<pose>0 0 1 0 0 0</pose>\n      <static>true</static>',
])
def test_ground_reference_rejects_changed_collision_geometry(
    tmp_path: Path, replacement: str,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    original = harness.resolve_repo_path(str(manifest["world_path"])).read_text(encoding="utf-8")
    if replacement.startswith("<normal>"):
        changed = original.replace("<normal>0 0 1</normal>", replacement, 1)
    else:
        changed = original.replace("<static>true</static>", replacement, 1)
    assert changed != original
    world_path = tmp_path / "changed.sdf"
    world_path.write_text(changed, encoding="utf-8")
    manifest["world_path"] = str(world_path)
    with pytest.raises(ValueError, match="ground_reference_(plane_unsupported|pose_unsupported)"):
        ground_reference.from_managed_world(manifest, _state(manifest))


def test_integrated_health_fails_closed_when_runtime_omits_one_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    runtime_telemetry = _runtime_telemetry(manifest)
    runtime_telemetry["vehicles"] = runtime_telemetry["vehicles"][:2]

    payload = _collect(
        tmp_path,
        monkeypatch,
        mode="integrated",
        runtime_telemetry=runtime_telemetry,
        mavlink_probe=lambda *args: pytest.fail("MAVLink probe was called"),
    )

    assert payload["ready"] is False
    assert "runtime_telemetry_missing" in payload["vehicles"][2]["reason"]


def test_health_rejects_one_px4_stream_reused_as_another_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    valid_probe = _mavlink_probe(manifest)

    def duplicate_probe(endpoint: str, timeout_s: float, stability_window_s: float):  # type: ignore[no-untyped-def]
        result = valid_probe(endpoint, timeout_s, stability_window_s)
        if endpoint.endswith(":14542"):
            result["observed_system_ids"] = [2]
        return result

    payload = _collect(
        tmp_path,
        monkeypatch,
        mavlink_probe=duplicate_probe,
    )

    assert payload["ready"] is False
    assert payload["unique_system_ids"] is False
    assert "system_id_mismatch" in payload["vehicles"][2]["reason"]


def test_health_rejects_stale_local_position(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    valid_probe = _mavlink_probe(manifest)

    def stale_probe(endpoint: str, timeout_s: float, stability_window_s: float):  # type: ignore[no-untyped-def]
        result = valid_probe(endpoint, timeout_s, stability_window_s)
        if endpoint.endswith(":14541"):
            result["telemetry_fresh"] = False
            result["reason"] = "telemetry_stale"
        return result

    payload = _collect(tmp_path, monkeypatch, mavlink_probe=stale_probe)

    assert payload["ready"] is False
    assert payload["vehicles"][1]["telemetry_fresh"] is False
    assert "telemetry_stale" in payload["vehicles"][1]["reason"]


def test_health_rejects_process_identity_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = harness.load_manifest(MANIFEST_PATH)
    state = _state(manifest)
    valid_reader = _identity_reader(state)

    def mismatched_reader(pid: int) -> harness.ProcessIdentityReadResult:
        result = valid_reader(pid)
        assert result.identity is not None
        if pid == 5002:
            identity = harness.ProcessIdentity(
                **(
                    result.identity.to_dict()
                    | {"proc_start_time_ticks": 999_999}
                )
            )
            return harness.ProcessIdentityReadResult(
                code=harness.IDENTITY_OBSERVED,
                identity=identity,
            )
        return result

    payload = _collect(
        tmp_path,
        monkeypatch,
        identity_reader=mismatched_reader,
    )

    assert payload["ready"] is False
    assert payload["vehicles"][1]["process_identity_valid"] is False
    assert "process_identity_mismatch" in payload["vehicles"][1]["reason"]


def test_parse_gazebo_clock_samples_and_detect_advancement() -> None:
    output = """
sim { sec: 12 nsec: 100000000 }
real { sec: 99 nsec: 0 }
sim { sec: 12 nsec: 300000000 }
"""

    assert health.parse_gazebo_clock_samples(output) == [12.1, 12.3]


def test_health_cli_persists_latest_machine_readable_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "health" / "latest.json"
    payload = {
        "contract_version": "1.0",
        "status": "ready",
        "ready": True,
        "vehicles": [],
    }
    monkeypatch.setattr(health_three_uav, "load_manifest", lambda path: {})
    monkeypatch.setattr(
        health_three_uav,
        "require_standalone_endpoints",
        lambda manifest: None,
    )
    monkeypatch.setattr(
        health_three_uav,
        "collect_health",
        lambda *args, **kwargs: payload,
    )

    assert health_three_uav.main(["--output", str(output_path)]) == 0
    assert json.loads(output_path.read_text(encoding="utf-8")) == payload


@pytest.mark.parametrize("failure", ["world", "model", "clock"])
def test_integrated_simulation_failure_blocks_readiness(tmp_path, monkeypatch, failure):
    manifest = harness.load_manifest(MANIFEST_PATH)
    overrides = {"world": {"world_probe": lambda: ["wrong_world"]},
                 "model": {"model_probe": lambda: {"x500_0", "x500_1"}},
                 "clock": {"clock_probe": lambda *a, **k: {"clock_advancing": False, "reason": "gazebo_clock_slow", "evidence": {}}}}[failure]
    result = _collect(tmp_path, monkeypatch, mode="integrated",
        runtime_telemetry=_runtime_telemetry(manifest), overrides=overrides)
    assert not result["ready"]
    assert result["simulation_status"] == "not_ready"


@pytest.mark.parametrize("failure", ["expired", "run", "duplicate", "message_time", "boolean"])
def test_integrated_rejects_unusable_runtime_evidence(tmp_path, monkeypatch, failure):
    manifest = harness.load_manifest(MANIFEST_PATH)
    evidence = _runtime_telemetry(manifest)
    if failure == "expired":
        evidence["source_timestamp"] = "2020-01-01T00:00:00Z"
    elif failure == "run":
        evidence["run_id"] = "another-run"
    elif failure == "duplicate":
        evidence["vehicles"].append(copy.deepcopy(evidence["vehicles"][0]))
    elif failure == "message_time":
        evidence["vehicles"][0]["position_timestamp"] = "2020-01-01T00:00:00Z"
    else:
        evidence["vehicles"][0]["heartbeat_fresh"] = "true"
    result = _collect(tmp_path, monkeypatch, mode="integrated", runtime_telemetry=evidence)
    assert not result["ready"]
    assert result["simulation_status"] == "ready"
    assert result["system_status"] == "unknown"


def test_integrated_health_cli_never_checks_or_binds_standalone_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_path = tmp_path / "health" / "integrated.json"
    telemetry_path = tmp_path / "runtime-telemetry.json"
    telemetry_path.write_text(
        json.dumps({"contract_version": "1.0", "vehicles": []}),
        encoding="utf-8",
    )
    payload = {
        "contract_version": "1.0",
        "mode": "integrated",
        "status": "ready",
        "ready": True,
        "vehicles": [],
    }
    monkeypatch.setattr(health_three_uav, "load_manifest", lambda path: {})
    monkeypatch.setattr(
        health_three_uav,
        "require_standalone_endpoints",
        lambda manifest: pytest.fail("integrated mode checked a MAVLink endpoint"),
    )

    def collect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["mode"] == "integrated"
        assert kwargs["runtime_telemetry"]["contract_version"] == "1.0"
        return payload

    monkeypatch.setattr(health_three_uav, "collect_health", collect)

    assert health_three_uav.main(
        [
            "--mode",
            "integrated",
            "--runtime-telemetry",
            str(telemetry_path),
            "--output",
            str(output_path),
        ]
    ) == 0
    assert json.loads(output_path.read_text(encoding="utf-8")) == payload
