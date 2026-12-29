"""Independent scoring of one fictional card-sort unit, never a policy input."""
from __future__ import annotations

_NODES = ("A", "B", "C")
_EVENT = {"node", "seq", "owner_epoch", "kind", "at_ms", "completed", "values"}
_GRANT = {"at_ms", "from_node", "to_node", "owner_epoch", "release_seq", "completed", "values"}


def _nat(n, minimum=0):
    return type(n) is int and n >= minimum


def _window(rows, stamp, end_ms):
    # Cut each table by its own clock before interpreting any future payload.
    for row in rows:
        if not isinstance(row, dict) or not _nat(row.get(stamp)):
            raise ValueError("invalid_score_timestamp")
        if row[stamp] <= end_ms:
            yield row


def _checkpoint(row):
    return (_nat(row["completed"]) and isinstance(row["values"], list)
            and len(row["values"]) == row["completed"] and _nat(row["owner_epoch"], 1)
            and all(type(v) is int for v in row["values"]))


def _event(row):
    return (row.keys() == _EVENT and row["node"] in _NODES and _nat(row["seq"], 1)
            and _nat(row["at_ms"]) and _checkpoint(row))


def _local(cards, owner, events, grants):
    """Replay the emitter's ownership chain, checking products against original inputs."""
    expected = [card % 3 for card in cards]
    last_seq = dict.fromkeys(_NODES, 0)
    epoch, completed, previous_ms = 1, 0, 0
    state, finished = "pending", None
    grants = iter(grants)
    checkpoints = []
    for index, row in enumerate(events):
        if not _event(row):
            raise ValueError("malformed_local_event")
        kind, at = row["kind"], row["at_ms"]
        if row["node"] != owner or row["owner_epoch"] != epoch:
            raise ValueError("owner_conflict")
        if row["seq"] != last_seq[owner] + 1:
            raise ValueError("local_sequence_gap_or_conflict")
        if at < previous_ms:
            raise ValueError("local_time_rollback")
        last_seq[owner], previous_ms = row["seq"], at
        if state == "pending" and kind == "accepted":
            state = "active"
        elif state == "active" and kind == "progress" and completed < len(cards):
            completed += 1
        elif state == "active" and kind == "result" and completed == len(cards):
            state, finished = "finished", at
        elif state == "active" and kind == "released" and completed < len(cards):
            state = "released"
        else:
            raise ValueError("invalid_local_transition")
        if row["completed"] != completed or row["values"] != expected[:completed]:
            raise ValueError("incorrect_product_or_checkpoint")
        if state != "released":
            continue
        grant = next(grants, None)
        if grant is None:
            continue  # There may legitimately be no transfer by the cut.
        if (grant.keys() != _GRANT or not _checkpoint(grant) or not _nat(grant["release_seq"], 1)
                or grant["from_node"] != owner or grant["to_node"] not in _NODES or grant["to_node"] == owner
                or grant["owner_epoch"] != epoch + 1 or grant["release_seq"] != row["seq"]
                or grant["at_ms"] < at or grant["completed"] != completed or grant["values"] != row["values"]):
            raise ValueError("invalid_handoff")
        checkpoints.append((index, grant["at_ms"]))
        state, owner, epoch = "pending", grant["to_node"], epoch + 1
        previous_ms = grant["at_ms"] + 1  # A recipient cannot already hold the new grant.
    if next(grants, None) is not None:
        raise ValueError("grant_without_release")
    return finished, dict(checkpoints)


def score_unit(unit_id: str, initial_owner: str, cards: list[int], events: list[dict],
               grants: list[dict], received: list[dict], *, deadline_ms: int, end_ms: int) -> dict:
    """Score one pre-partitioned work key. Missing receipts are uncertainty, not failure.

    Completion time measures local work; verification time is when all its evidence
    first became available to ground. Neither observation grants ownership.
    """
    if (not isinstance(unit_id, str) or not unit_id.strip() or initial_owner not in _NODES
            or not isinstance(cards, list) or not cards or any(type(c) is not int for c in cards)
            or not _nat(deadline_ms) or not _nat(end_ms)):
        raise ValueError("invalid_score_input")
    local = list(_window(events, "at_ms", end_ms))
    transfers = list(_window(grants, "at_ms", end_ms))
    try:
        finished, checkpoints = _local(cards, initial_owner, local, transfers)
    except ValueError as exc:
        return {"unit_id": unit_id, "verified": False, "verified_ms": None,
                "local_completed_ms": None, "by_deadline": False, "faults": [str(exc)]}

    faults = set()
    originals = {(e["node"], e["seq"]): e for e in local}
    first_seen = {}
    for receipt in _window(received, "seen_ms", end_ms):
        row = {k: v for k, v in receipt.items() if k != "seen_ms"}
        if not _event(row):
            faults.add("malformed_receipt")
            continue
        key, seen = (row["node"], row["seq"]), receipt["seen_ms"]
        if seen < row["at_ms"]:
            faults.add("receipt_before_production")
        elif key not in originals or row != originals[key]:
            faults.add("receipt_conflict")
        else:
            first_seen[key] = min(seen, first_seen.get(key, seen))

    # A late replay may fill a gap but must never legitimize a premature handoff.
    last_seen, missing = 0, False
    for index, row in enumerate(local):
        when = first_seen.get((row["node"], row["seq"]))
        if when is None:
            missing = True
        else:
            last_seen = max(last_seen, when)
        if index in checkpoints and (missing or last_seen > checkpoints[index]):
            faults.add("grant_before_reconciliation")
    verified = finished is not None and not missing and not faults
    return {"unit_id": unit_id, "verified": verified, "verified_ms": last_seen if verified else None,
            "local_completed_ms": finished, "by_deadline": verified and finished <= deadline_ms,
            "faults": sorted(faults)}
