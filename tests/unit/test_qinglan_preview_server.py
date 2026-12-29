"""Exercise the independent HTTP handler with a memory-only client, no sockets."""
from __future__ import annotations

from email.parser import BytesParser
from io import BytesIO
import json
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from uav_runtime.http import local_model_preview, qinglan_preview_server as city
from uav_runtime.http.local_model_preview import LocalPreviewModel, PREVIEW_PATH


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("city tests must not open a socket")

    monkeypatch.setattr(socket, "socket", forbidden)


@pytest.fixture
def artifact(tmp_path):
    rows = [
        ("qinglan-campus-runway", "园区跑道", ["跑道"]),
        ("qinglan-campus-control-tower", "测控塔", ["园区塔台"]),
        ("qinglan-river-interchange", "滨河立交", ["高架立交"]),
        ("qinglan-riverside-stadium", "滨河体育场", ["体育场"]),
        ("qinglan-river-reference", "青岚河", ["河道"]),
    ]
    data = {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1",
            "catalog_id": "qinglan-city-entities-v1", "catalog_version": "1.0",
            "catalog": [{"entity_id": key, "label": name, "aliases": aliases} for key, name, aliases in rows],
            "preview_only_entity_ids": [row[0] for row in rows[:4]],
            "reference_only_entity_ids": [rows[-1][0]],
            "geometry_by_entity_id": {rows[0][0]: {"geometry": "not passed to the model"}}}
    path = tmp_path / "qinglan-catalog-fixture.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path, data


@pytest.fixture
def service(artifact):
    return city.QinglanPreview(artifact[0], model=LocalPreviewModel())


class InMemoryClient:
    def __init__(self, raw):
        self.incoming = BytesIO(raw)
        self.outgoing = bytearray()

    def makefile(self, mode, _buffering):
        assert mode == "rb"
        return self.incoming

    def sendall(self, data):
        self.outgoing.extend(data)

    def settimeout(self, _timeout):
        pass


def request(service, method="POST", path=PREVIEW_PATH, *, payload=None, raw=None, origin="http://localhost:5179",
            host="127.0.0.1:18767", remote="127.0.0.1", extra_headers=(), content_type="application/json"):
    if raw is None:
        raw = json.dumps(payload if payload is not None else {"objective": "巡检园区跑道"}, ensure_ascii=False).encode()
    headers = [f"Host: {host}", f"Content-Type: {content_type}", f"Content-Length: {len(raw)}", *extra_headers]
    if origin is not None:
        headers.append(f"Origin: {origin}")
    wire = "\r\n".join([f"{method} {path} HTTP/1.1", *headers, "", ""]).encode("ascii") + raw
    client = InMemoryClient(wire)
    city._handler(service)(client, (remote, 54321), SimpleNamespace(server_port=18767))
    header_bytes, _, body_bytes = bytes(client.outgoing).partition(b"\r\n\r\n")
    status_line, _, headers = header_bytes.partition(b"\r\n")
    return int(status_line.split()[1]), BytesParser().parsebytes(headers), json.loads(body_bytes) if body_bytes else None


def test_model_reply_can_select_city_object_but_never_a_physical_target(service, monkeypatch):
    seen = []

    def substitute(model_input, *args, **kwargs):
        seen.append(json.loads(model_input))
        return '{"t":[4],"r":[],"x":[],"only":false}'

    monkeypatch.setattr(local_model_preview, "_request_candidate", substitute)
    status, headers, result = request(service)
    assert status == 200 and headers["Access-Control-Allow-Origin"] == "http://localhost:5179"
    assert result["execution_authorized"] is False and result["contract_version"] == "1.0"
    assert result["intent_source"] == "local_model" and result["fallback_reason"] is None
    assert result["model_diagnostics"]["adopted"] is True
    intent = result["intent_resolution"]
    assert intent["catalog"] == city._IDENTITY
    assert intent["bindings"]["targets"] == []
    assert intent["bindings"]["preview_only_targets"] == [{"entity_id": "qinglan-riverside-stadium", "evidence": ""}]
    assert result["plan"]["preview_binding"]["steps_are_outline"] is True
    assert result["plan"]["preview_binding"]["bindings"] == intent["bindings"]
    assert set(seen[0]) == {"原话", "目录"} and len(seen[0]["目录"]) == 5
    assert seen[0]["目录"][-1]["仅参照"] is True
    assert "not passed to the model" not in json.dumps(seen)


def test_model_offline_falls_back_and_retains_explicit_city_order(service, monkeypatch):
    def offline(*args, **kwargs):
        raise OSError("synthetic offline model")

    monkeypatch.setattr(local_model_preview, "_request_candidate", offline)
    status, _, result = request(service, payload={"objective": "先核对园区跑道，再核对滨河体育场"})
    assert status == 200 and result["execution_authorized"] is False
    assert result["intent_source"] == "rules" and result["fallback_reason"] == "model_unavailable"
    bindings = result["intent_resolution"]["bindings"]
    assert bindings["target_order_basis"] == "explicit_sequence"
    assert [x["entity_id"] for x in bindings["preview_only_targets"]] == [
        "qinglan-campus-runway", "qinglan-riverside-stadium",
    ]


def test_city_preview_never_opens_the_live_audit_path(service, monkeypatch, tmp_path):
    live_audit = tmp_path / "should-not-be-created" / "runtime.audit.jsonl"
    monkeypatch.setenv("UAV_RUNTIME_AUDIT_PATH", str(live_audit))
    monkeypatch.setattr(local_model_preview, "_request_candidate", lambda *_a, **_k: '{"t":[1],"r":[],"x":[],"only":false}')
    assert request(service)[0] == 200
    assert not live_audit.parent.exists()


@pytest.mark.parametrize("dropped", ["reference", "exclusion"])
def test_model_omitting_either_explicit_role_does_not_get_adopted(service, monkeypatch, dropped):
    candidate = {"t": [4], "r": [5] if dropped == "exclusion" else [],
                 "x": [5] if dropped == "reference" else [], "only": True}
    raw = json.dumps(candidate, separators=(",", ":"))
    attempts = []

    def substitute(*_args, **kwargs):
        attempts.append(kwargs["seed"])
        return raw

    monkeypatch.setattr(local_model_preview, "_request_candidate", substitute)
    objective = "青岚河只用来定位，不用核对；本轮只核对滨河体育场。"
    status, _, result = request(service, payload={"objective": objective})
    assert status == 200 and result["execution_authorized"] is False
    assert attempts == [11, 29]
    assert result["intent_source"] == "rules" and result["fallback_reason"] == "model_invalid_output"
    diagnostic = result["model_diagnostics"]
    assert diagnostic["adopted"] is False and diagnostic["not_adopted_reason"] == "MODEL_EXPLICIT_ROLE_DROPPED"
    assert [row["raw_text"] for row in diagnostic["attempts"]] == [raw, raw]
    bindings = result["intent_resolution"]["bindings"]
    assert [item["entity_id"] for item in bindings["reference_only"]] == ["qinglan-river-reference"]
    assert [item["entity_id"] for item in bindings["excluded_targets"]] == ["qinglan-river-reference"]


def test_model_can_recover_on_retry_and_still_choose_targets(service, monkeypatch):
    # Same raw error as the observed real-model case, then a distinct lawful choice.
    replies = iter(['{"t":[4],"r":[5],"x":[],"only":false}', '{"t":[2],"r":[5],"x":[5],"only":false}'])
    monkeypatch.setattr(local_model_preview, "_request_candidate", lambda *_a, **_k: next(replies))
    objective = "青岚河只用来定位，不用核对；巡检滨河体育场。"
    _, _, result = request(service, payload={"objective": objective})
    assert result["intent_source"] == "local_model" and result["fallback_reason"] is None
    assert result["intent_resolution"]["bindings"]["preview_only_targets"][0]["entity_id"] == "qinglan-campus-control-tower"
    assert [attempt["adopted"] for attempt in result["model_diagnostics"]["attempts"]] == [False, True]


@pytest.mark.parametrize(("objective", "reason"), [
    ("巡检青岚河", "TARGET_REFERENCE_ONLY"),
    ("巡检东北视觉标记", "TARGET_NOT_IN_CATALOG"),
])
def test_city_reference_and_unrelated_live_target_never_reach_model(service, monkeypatch, objective, reason):
    def forbidden(*args, **kwargs):
        pytest.fail("blocked intent must not reach the model")

    monkeypatch.setattr(local_model_preview, "_request_candidate", forbidden)
    _, _, result = request(service, payload={"objective": objective})
    assert result["plan"] is None and result["execution_authorized"] is False
    assert result["intent_resolution"]["reason_code"] == reason
    assert result["fallback_reason"] is None and "model_diagnostics" not in result


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/api/plans/execute"), ("POST", "/api/plans/preview"), ("POST", "/api/actions/land"),
    ("POST", "/api/actions/takeoff"), ("POST", "/api/simulation/evidence"),
    ("GET", "/api/vehicle-snapshot"), ("GET", PREVIEW_PATH), ("PUT", PREVIEW_PATH),
    ("POST", PREVIEW_PATH + "?scene_id=simple_recon_v0_1"),
])
def test_no_flight_state_or_extra_route(monkeypatch, service, method, path):
    def forbidden(*_):
        pytest.fail("non-preview route must not evaluate an objective")

    monkeypatch.setattr(service, "preview", forbidden)
    status, _, result = request(service, method, path)
    assert status in (404, 405)
    assert result == {"error": "qinglan_preview_only", "execution_authorized": False}


@pytest.mark.parametrize("extra", [
    {"scene_id": "simple_recon_v0_1"}, {"catalog": {}}, {"intent_source": "local_model"},
    {"mission_type": "simple_takeoff_land"}, {"dry_run": True}, {"operator_id": "demo"},
    {"decision": "approve"}, {"execution_authorized": True}, {"model_url": "http://example.invalid"},
])
def test_objective_is_the_only_parameter(service, extra):
    status, _, result = request(service, payload={"objective": "巡检园区跑道", **extra})
    assert status == 400 and result == {"error": "qinglan_preview_objective_only", "execution_authorized": False}


@pytest.mark.parametrize("kwargs", [
    {"origin": "https://outside.invalid"}, {"host": "outside.invalid:18767"}, {"remote": "192.0.2.5"},
    {"extra_headers": ("Origin: http://localhost:5178",)},
])
def test_no_external_clients_or_ambiguous_origin(service, kwargs):
    status, headers, result = request(service, **kwargs)
    assert status == 403 and result["execution_authorized"] is False
    assert headers.get("Access-Control-Allow-Origin") is None


def test_cors_preflight_only_allows_the_city_preview(service):
    extra = ("Access-Control-Request-Method: POST", "Access-Control-Request-Headers: content-type")
    status, headers, body = request(service, "OPTIONS", extra_headers=extra)
    assert status == 204 and body is None
    assert headers["Access-Control-Allow-Origin"] == "http://localhost:5179"
    assert headers["Access-Control-Allow-Methods"] == "POST"
    assert headers["Access-Control-Allow-Headers"] == "Content-Type"
    assert request(service, "OPTIONS", "/api/plans/execute", extra_headers=extra)[0] == 404


@pytest.mark.parametrize(("kwargs", "expected"), [
    ({"raw": b'{"objective":"one","objective":"two"}'}, 400),
    ({"raw": b'{"objective":"\\ud800"}'}, 400),
    ({"raw": b"x" * 4097}, 400),
    ({"extra_headers": ("Content-Length: 12",)}, 400),
    ({"extra_headers": ("Transfer-Encoding: chunked",)}, 415),
    ({"content_type": "text/plain"}, 415),
])
def test_invalid_json_and_request_framing_fail_closed(service, kwargs, expected):
    status, _, result = request(service, **kwargs)
    assert status == expected and result["execution_authorized"] is False


@pytest.mark.parametrize(("field", "value", "error"), [
    ("map_version", "simple_recon_v0_1-map-1", "qinglan_catalog_identity_mismatch"),
    ("reference_only_entity_ids", [], "qinglan_catalog_roles_required"),
    ("preview_only_entity_ids", ["qinglan-river-reference"], "INTENT_CATALOG_INVALID"),
])
def test_wrong_identity_or_roles_fail_at_startup(artifact, field, value, error):
    path, data = artifact
    path.write_text(json.dumps({**data, field: value}), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        city.QinglanPreview(path, model=LocalPreviewModel())


def test_separate_server_construction_only_binds_local_city_port(service, monkeypatch):
    calls = []
    monkeypatch.setattr(city, "ThreadingHTTPServer", lambda addr, handler: calls.append((addr, handler)))
    with pytest.raises(ValueError, match="LIVE Runtime port"):
        city.create_server(service, port=8765)
    assert calls == []
    city.create_server(service)
    assert calls[0][0] == ("127.0.0.1", 18767)


def test_city_process_does_not_import_the_live_runtime_stack():
    result = subprocess.run(
        [sys.executable, "-B", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
from uav_runtime.http import qinglan_preview_server
assert not {"uav_runtime.http.routes", "uav_runtime.runtime.vehicle_registry",
            "uav_runtime.adapters.mavlink_backend_session"} & sys.modules.keys()
""", str(Path(city.__file__).resolve().parents[2])],
        check=False, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_drafts_use_existing_origin_guard_and_do_not_enable_execution(service, monkeypatch):
    from uav_runtime.research.catalog import QINGLAN_CATALOG_SHA256

    root = "/api/research/task-drafts/"
    body = {"catalog_sha256": QINGLAN_CATALOG_SHA256}
    assert request(service, path=root + "open", payload=body)[0] == 404
    path = Path(__file__).resolve().parents[2] / "frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json"
    app = city.QinglanPreview(path, model=LocalPreviewModel(), enable_task_drafts=True)
    assert request(app, path=root + "open", origin="https://invalid.example", payload=body)[0] == 403
    assert request(app, path="/api/plans/execute", payload=body)[0] == 404
    assert request(app, path=root + "open", payload={**body, "execution_authorized": True})[0] == 400
    assert request(app, path=root + "open", payload={"catalog_sha256": "0" * 64})[0] == 409
    status, _, opened = request(app, path=root + "open", payload=body)
    assert status == 200 and opened["confirmed"]["targets"] == []
    sid = {"session_id": opened["session_id"]}
    _, _, proposed = request(app, path=root + "preview", payload={
        **sid, "turn": 1, "base_revision": 0, "objective": "先巡检测控塔，再核对滨河体育场。"})
    turn = proposed["turns"][0]
    assert turn["status"] == "proposed" and not turn["model_called"]
    assert proposed["revision"] == 0
    _, _, adopted = request(app, path=root + "adopt", payload={
        **sid, "proposal_id": turn["proposal_id"], "decision": "adopt_draft", "base_revision": 0})
    assert adopted["revision"] == 1 and adopted["confirmed"] == turn["candidate"]
    for reply in (opened, proposed, adopted):
        assert reply["execution_authorized"] is False and reply["plan"] is None
    # A separate single-turn preview can still call the model, never the draft engine.
    monkeypatch.setattr(local_model_preview, "_request_candidate",
                        lambda *args, **kwargs: '{"t":[1],"r":[],"x":[],"only":false}')
    assert request(app, payload={"objective": "巡检园区跑道"})[0] == 200
    assert request(app, path=root + "inspect", payload=sid)[2] == adopted
