"""Publish only simulator evidence to the existing loopback Runtime API."""
from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

TRIAL_CALIBRATION_SCOPE = "sitl_uav01_round2"
THREE_SERIAL_CALIBRATION_SCOPE = "sitl_three_serial_v1"
TRIAL_CALIBRATION_TTL_MS = 300000

try:
    from .evidence import freshness
except ImportError:
    from evidence import freshness


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("runtime_evidence_redirect_refused")


def prepare_publication(evidence: dict[str, Any], *, now: float | None = None,
                        max_ttl_ms: float = 60000) -> dict[str, Any]:
    valid, reason, age_ms = freshness(evidence, now=now, max_ttl_ms=max_ttl_ms)
    if not valid:
        raise ValueError(reason)
    result = copy.deepcopy(evidence)
    remaining = int(result["valid_for_ms"] - (age_ms or 0))
    if remaining < 100:
        raise ValueError("evidence_ttl_exhausted")
    # Runtime 3fa42eb measures TTL from reception. Cap it to the remaining
    # producer lifetime; never rewrite source_timestamp to rejuvenate a file.
    result["valid_for_ms"] = remaining
    return result


def loopback_api_base(api_base: str) -> str:
    parsed = urllib.parse.urlsplit(api_base)
    if (parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path.rstrip("/") != "/api"):
        raise ValueError("runtime_evidence_requires_loopback_api")
    return api_base.rstrip("/")


def read_runtime_telemetry(api_base: str) -> dict[str, Any] | None:
    """Read the run-bound envelope. An unbound bridge supplies no telemetry."""
    url = loopback_api_base(api_base) + "/simulation/runtime-telemetry"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(url, timeout=3) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 503 and json.load(exc) == {
                "error": "runtime_run_id_required", "flight_command_sent": False
            }:
                return None
        raise
    if not isinstance(payload, dict):
        raise ValueError("runtime_telemetry_not_object")
    return payload


def publish(api_base: str, evidence: dict[str, Any], *, kind: str = "simulation") -> dict[str, Any]:
    api_base = loopback_api_base(api_base)
    routes = {"simulation": "/simulation/evidence", "calibration": "/coordinates/calibration"}
    if kind not in routes:
        raise ValueError("unsupported_evidence_kind")
    max_ttl_ms = 60000
    if kind == "calibration":
        details = evidence.get("evidence")
        fixed = details.get("fixed_translation") if isinstance(details, dict) else None
        authorization = fixed.get("authorization") if isinstance(fixed, dict) else None
        if (isinstance(authorization, dict)
                and authorization.get("scope") in (TRIAL_CALIBRATION_SCOPE, THREE_SERIAL_CALIBRATION_SCOPE)
                and re.fullmatch(r"[a-f0-9]{64}", str(authorization.get("approval_sha256", "")))):
            max_ttl_ms = TRIAL_CALIBRATION_TTL_MS
    payload = prepare_publication(evidence, max_ttl_ms=max_ttl_ms)
    request = urllib.request.Request(api_base + routes[kind],
        data=json.dumps(payload, allow_nan=False).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=3) as response:
        return {"http_status": response.status, "response": json.load(response),
                "published_source_timestamp": payload["source_timestamp"],
                "published_valid_for_ms": payload["valid_for_ms"]}
