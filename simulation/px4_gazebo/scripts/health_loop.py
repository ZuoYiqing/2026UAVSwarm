#!/usr/bin/env python3
"""Publish fresh integrated Gazebo health for one managed SITL run."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from calibration_loop import (
    _sleep_watching, clear_pid_file, exclusive_worker, read_pid_file, state_run_id, write_pid_file,
)
from evidence import atomic_json
from harness import RUNTIME_ROOT, STATE_PATH, load_manifest
from health import collect_health
from runtime_evidence import loopback_api_base, publish, read_runtime_telemetry
from sample_calibration import resolve_manifest_path


DEFAULT_RUNTIME_API = "http://127.0.0.1:8765/api"
PERIOD_S = 6.0
PID_PATH = RUNTIME_ROOT / "health_loop.pid"
LOCK_PATH = RUNTIME_ROOT / "health_loop.lock"
OUTPUT_PATH = RUNTIME_ROOT / "health/latest.json"


def collect_and_publish(
    manifest: dict[str, Any], api: str, *, state_path: Path, run_id: str, output: Path
) -> dict[str, Any] | None:
    """Return None if the worker's run was retired. Never publish a saved report."""
    if state_run_id(state_path) != run_id:
        return None

    def runtime_telemetry() -> dict[str, Any] | None:
        evidence = read_runtime_telemetry(api)
        if evidence is None:
            return None
        if evidence.get("run_id") != run_id:
            raise ValueError("runtime_health_telemetry_run_mismatch")
        if evidence.get("scene_id") != manifest["scene_id"]:
            raise ValueError("runtime_health_telemetry_scene_mismatch")
        return evidence

    # Wait for the intended Runtime before spending a Gazebo probe. The provider
    # reads again after the probe so vehicle samples are checked at their real age.
    runtime_telemetry()
    payload = collect_health(
        manifest, timeout_s=5.0, mode="integrated", runtime_telemetry_provider=runtime_telemetry,
    )
    evidence = payload["runtime_evidence"]
    if state_run_id(state_path) != run_id:
        return None
    if evidence.get("run_id") != run_id:
        raise ValueError("health_evidence_run_mismatch")
    try:
        payload["publication"] = publish(api, evidence)
    except (OSError, ValueError) as exc:
        payload["publication"] = {"error": f"{type(exc).__name__}:{exc}"}
    atomic_json(output, payload)
    return payload


def run_loop(
    manifest: dict[str, Any], api: str, *, state_path: Path, run_id: str, output: Path, once: bool,
) -> int:
    while state_run_id(state_path) == run_id:
        started = time.monotonic()
        try:
            payload = collect_and_publish(manifest, api, state_path=state_path, run_id=run_id, output=output)
            if payload is None:
                return 0
            log = {"status": payload["status"], "reason": payload["reason"]}
            result = payload["publication"]
            if "error" in result:
                log["publication_error"] = result["error"]
            else:
                log["http_status"] = result["http_status"]
                log["published_valid_for_ms"] = result["published_valid_for_ms"]
            ok = payload["ready"] and result.get("http_status") == 200
        except (OSError, ValueError) as exc:
            log = {"status": "not_ready", "reason": f"{type(exc).__name__}:{exc}"}
            ok = False
        elapsed = time.monotonic() - started
        print(json.dumps({**log, "run_id": run_id, "wall_elapsed_ms": round(elapsed * 1000)}), flush=True)
        if once:
            return 0 if ok else 1
        if not _sleep_watching(max(0.0, PERIOD_S - elapsed), state_path, run_id):
            break
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Defaults to the active harness manifest")
    parser.add_argument("--runtime", default=DEFAULT_RUNTIME_API)
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    try:
        api = loopback_api_base(args.runtime)
        run_id = state_run_id(STATE_PATH)
        if run_id is None:
            raise ValueError("health_loop_requires_managed_run")
        config = resolve_manifest_path(args.config, state_path=STATE_PATH).resolve()
        state = json.loads(STATE_PATH.read_bytes())
        if state.get("run_id") != run_id or state.get("manifest_path") != str(config):
            raise ValueError("health_loop_manifest_or_run_mismatch")
        manifest = load_manifest(config)
        deadline = time.monotonic() + 20.0
        while state_run_id(STATE_PATH) == run_id:
            with exclusive_worker(LOCK_PATH) as owned:
                if owned:
                    pid = os.getpid()
                    write_pid_file(PID_PATH, pid, run_id)
                    try:
                        return run_loop(manifest, api, state_path=STATE_PATH, run_id=run_id,
                                        output=args.output, once=args.once)
                    finally:
                        clear_pid_file(PID_PATH, pid)
            existing = read_pid_file(PID_PATH)
            if existing is not None and existing[1] == run_id:
                print(f"health_loop: run {run_id} already has a publisher", flush=True)
                return 0
            if time.monotonic() >= deadline:
                raise ValueError("health_loop_lock_timeout")
            if not _sleep_watching(.5, STATE_PATH, run_id):
                return 0
        return 0
    except (OSError, ValueError) as exc:
        print(f"health_loop: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
