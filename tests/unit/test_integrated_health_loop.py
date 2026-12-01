"""Periodic integrated health publishing through the existing Runtime owner."""

import io
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "simulation/px4_gazebo/scripts"
sys.path.insert(0, str(SCRIPTS))

import health_loop
import runtime_evidence


API = "http://127.0.0.1:8765/api"
MANIFEST = {"scene_id": "simple_recon_v0_1"}
RUN = "current-run"


def test_publisher_reads_runtime_again_after_gazebo_sampling(monkeypatch, tmp_path):
    queries = iter([10, 15])
    checked_times = []
    monkeypatch.setattr(health_loop, "state_run_id", lambda _: RUN)
    monkeypatch.setattr(health_loop, "read_runtime_telemetry", lambda _: {
        "scene_id": MANIFEST["scene_id"], "run_id": RUN, "sample": next(queries)
    })
    evidence = {"run_id": RUN, "source_timestamp": "2026-12-01T03:00:00Z", "valid_for_ms": 15000}

    def collect(_manifest, *, mode, timeout_s, runtime_telemetry_provider):
        assert mode == "integrated"
        checked_times.append(runtime_telemetry_provider()["sample"])
        return {"ready": True, "status": "ready", "reason": "ok", "runtime_evidence": evidence}

    monkeypatch.setattr(health_loop, "collect_health", collect)
    published = []

    def publish(api, payload):
        assert api == API
        published.append(payload)
        return {"http_status": 200, "published_valid_for_ms": 14800}

    monkeypatch.setattr(health_loop, "publish", publish)
    report_path = tmp_path / "health.json"
    report = health_loop.collect_and_publish(
        MANIFEST, API, state_path=tmp_path / "state.json", run_id=RUN, output=report_path
    )
    assert checked_times == [15]
    assert published == [evidence]
    assert report["publication"]["published_valid_for_ms"] == 14800
    assert "2026-12-01T03:00:00Z" in report_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("changed_at", ["runtime", "harness", "payload"])
def test_wrong_run_is_never_published(monkeypatch, tmp_path, changed_at):
    current = [RUN]
    monkeypatch.setattr(health_loop, "state_run_id", lambda _: current[0])
    monkeypatch.setattr(health_loop, "read_runtime_telemetry", lambda _: {
        "scene_id": MANIFEST["scene_id"], "run_id": "other" if changed_at == "runtime" else RUN
    })
    monkeypatch.setattr(health_loop, "publish", lambda *_a: pytest.fail("wrong run was published"))

    def collect(*_args, **_kwargs):
        if changed_at == "harness":
            current[0] = "other"
        return {"runtime_evidence": {"run_id": "other" if changed_at == "payload" else RUN}}

    monkeypatch.setattr(health_loop, "collect_health", collect)
    kwargs = {"state_path": tmp_path / "state.json", "run_id": RUN, "output": tmp_path / "health.json"}
    if changed_at in {"runtime", "payload"}:
        with pytest.raises(ValueError, match="run_mismatch"):
            health_loop.collect_and_publish(MANIFEST, API, **kwargs)
    else:
        assert health_loop.collect_and_publish(MANIFEST, API, **kwargs) is None
    assert not kwargs["output"].exists()


def test_cycle_budget_includes_probe_time(monkeypatch, tmp_path):
    timeline = iter([10.0, 14.63])
    monkeypatch.setattr(health_loop.time, "monotonic", lambda: next(timeline))
    monkeypatch.setattr(health_loop, "state_run_id", lambda _: RUN)
    monkeypatch.setattr(health_loop, "collect_and_publish", lambda *_a, **_kw: {
        "ready": True, "status": "ready", "reason": "ok",
        "publication": {"http_status": 200, "published_valid_for_ms": 14800},
    })
    waits = []
    monkeypatch.setattr(health_loop, "_sleep_watching", lambda timeout, *_a: waits.append(timeout) or False)
    assert health_loop.run_loop(MANIFEST, API, state_path=tmp_path / "state.json", run_id=RUN,
                                output=tmp_path / "health.json", once=False) == 0
    assert waits == [pytest.approx(1.37)]


def test_start_detaches_health_independently_of_calibration():
    launch = (SCRIPTS / "start_three_uav.sh").read_text(encoding="utf-8")
    assert 'setsid nohup python3 "${SCRIPT_DIR}/health_loop.py"' in launch
    assert launch.index("UAV_SIM_NO_AUTOHEALTH") < launch.index("health_loop.py") < launch.index("UAV_SIM_NO_AUTOCALIB")


def test_missing_runtime_run_binding_supplies_no_vehicle_telemetry(monkeypatch):
    class UnboundRuntime:
        def open(self, url, *, timeout):
            assert url == API + "/simulation/runtime-telemetry"
            raise HTTPError(url, 503, "Unavailable", {}, io.BytesIO(
                b'{"error":"runtime_run_id_required","flight_command_sent":false}'
            ))

    monkeypatch.setattr(runtime_evidence.urllib.request, "build_opener", lambda *_: UnboundRuntime())
    assert runtime_evidence.read_runtime_telemetry(API) is None
