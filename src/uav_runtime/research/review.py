"""Read a local research artifact; never restore a draft or modify a LIVE store."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from .fleet_replay import review_fleet
from .catalog import QINGLAN_CATALOG_SHA256, compact_digest
from .holdout import review_holdout
from .identity import research_identity
from .lab import SCHEMA as LAB_SCHEMA, review_lab
from .memory_replay import review_memory
from .motion_audit import review_motion
from .safe_json import decode_object
from .trace import review_trace

MAX_FILE_BYTES = 8 * 1024 * 1024
_COMPANIONS = {
    LAB_SCHEMA: (set(),),
    "distributed-research-trace-v1": (set(),),
    "task-memory-replay-v1": (set(), {"report"}),
    "qinglan-replay-v1": (set(), {"evidence"}),
    "qinglan-motion": (set(),),
    "qinglan-history-v1": ({"protocol", "experience"},),
}


def _kind(record: dict) -> str:
    matches = [name for name, match in (
        (LAB_SCHEMA, record.get("schema") == LAB_SCHEMA),
        ("distributed-research-trace-v1", record.get("schema") == "distributed-research-trace-v1"),
        ("task-memory-replay-v1", record.get("schema") == "task-memory-replay-v1"),
        ("qinglan-replay-v1", record.get("format") == "qinglan-replay-v1"),
        ("qinglan-motion", "window_us" in record and "nodes" in record),
        ("qinglan-history-v1", "paired_scores" in record),
    ) if match]
    if len(matches) != 1:
        raise ValueError("unknown_or_mixed_artifact")
    return matches[0]


def review_bytes(raw: bytes, **companions: bytes) -> dict:
    """Bind the review to exact input bytes, independently of local path and mtime."""
    inputs = {"artifact": raw, **companions}
    if any(not isinstance(data, bytes) or not 0 < len(data) <= MAX_FILE_BYTES for data in inputs.values()):
        raise ValueError("invalid_artifact_size")
    record = decode_object(raw, research_only=True)
    kind = _kind(record)
    if set(companions) not in _COMPANIONS[kind]:
        raise ValueError("wrong_companions")
    identity = research_identity(kind, record)
    side = {key: decode_object(data, research_only=True) for key, data in companions.items()}
    if kind == LAB_SCHEMA:
        summary = review_lab(record)
    elif kind == "distributed-research-trace-v1":
        summary = review_trace(record)
    elif kind == "task-memory-replay-v1":
        summary = review_memory(record, report_raw=companions.get("report"))
    elif kind == "qinglan-replay-v1":
        summary = review_fleet(record, raw=raw, evidence=side.get("evidence"))
        if "catalog_digest" in side.get("evidence", {}):
            # Paired and checked against the compact digest of the same reviewed document.
            identity.update(catalog_id=side["evidence"]["config"]["catalog_id"],
                            catalog_sha256=QINGLAN_CATALOG_SHA256, catalog_digest_kind="sorted_json_sha256",
                            source_compact_catalog_sha256=side["evidence"]["catalog_digest"])
    elif kind == "qinglan-history-v1":
        summary = review_holdout(record, protocol=side["protocol"], experience=side["experience"])
    else:
        summary = review_motion(record)
    digests = {key: sha256(data).hexdigest() for key, data in inputs.items()}
    return {
        "schema": "research-review-v1", "mode": "offline_review", "result": "consistent",
        "identity": identity, "input_sha256": digests, "review_id": compact_digest(digests),
        "summary": summary, "producer_authenticated": False, "live": False, "execution_authorized": False,
    }


def _read(path: Path) -> bytes:
    if path.as_posix().startswith("//") or not path.is_file():
        raise ValueError("local_file_required")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError("invalid_artifact_size")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("file", type=Path)
    for flag in ("evidence", "report", "protocol", "experience"):
        parser.add_argument("--" + flag, type=Path)
    args = vars(parser.parse_args(argv))
    try:
        data = _read(args.pop("file"))
        result = review_bytes(data, **{k: _read(p) for k, p in args.items() if p is not None})
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        # Do not echo paths, raw text or OS errors.
        reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch("[a-z_0-9]{1,80}", str(exc)) else "invalid_input"
        print(json.dumps({"schema": "research-review-v1", "result": "rejected", "reason_code": reason,
                          "live": False, "execution_authorized": False}))
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
