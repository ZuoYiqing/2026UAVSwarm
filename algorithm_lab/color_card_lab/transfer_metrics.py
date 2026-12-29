"""Retrospective blue-card transfer funnel for the pinned synthetic lab only.

Count local first-party events, never repeated network receipts as new actions.
The original evaluator is authoritative for verification; this reader cross-checks
its verdict against the observed chain. Never feed the returned fields to decide.
"""
from hashlib import sha256
import json


def _check(ok, reason):
    if not ok:
        raise ValueError("blue_trace_" + reason)


def _one(rows):
    _check(isinstance(rows, list) and len(rows) <= 1, "duplicate_transition")
    return rows[0] if rows else None


def _stamp(row, end):
    at = row["at_ms"]
    _check(type(at) is int and 0 <= at <= end, "timestamp")
    return at


def _events(unit, end):
    """Rebuild the local event chain from decisions and the actual B acceptance."""
    cards = unit["cards"]
    values = [card % 3 for card in cards]
    accepted = _one([e for e in unit["events"] if e["kind"] == "accepted" and e["node"] == "B"])
    expected = []
    node, epoch, seq, completed, previous = "A", 1, 0, 0, 0
    budget = None
    release = progressed = finished = None
    kind = "none"

    def emit(at, action):
        nonlocal seq
        seq += 1
        expected.append(dict(at_ms=at, node=node, owner_epoch=epoch, seq=seq, kind=action,
                             completed=completed, values=values[:completed]))

    def accept_b():
        nonlocal node, epoch, seq, budget
        _check(release and accepted and _stamp(accepted, end) > release["at_ms"], "acceptance")
        node, epoch, seq, budget = "B", 2, 0, 0
        emit(accepted["at_ms"], "accepted")

    emit(0, "accepted")
    for step in unit["decisions"]:
        at = _stamp(step, end)
        _check(previous < at and finished is None, "decision_order")
        previous = at
        if release and node == "A":
            accept_b()
        view, choice = step["view"], step["decision"]
        raw = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        _check(sha256(raw.encode()).hexdigest() == step["input_sha256"], "input_digest")
        if node == "B":
            _check(at >= accepted["at_ms"], "before_acceptance")
        _check((view["node"], view["unit_id"], view["owner_epoch"]) == (node, "blue", epoch)
               and view["completed"] == completed and view["total"] == len(cards), "holder_or_progress")
        if budget is None:
            budget = view["offline_budget"]
        _check(type(view["offline_budget"]) is int and view["offline_budget"] == budget >= 0, "budget")
        ready, connected = view["local_ready"], view["connected"]
        _check(type(ready) is bool and type(connected) is bool, "flags")
        if choice == "release":
            _check(node == "A" and release is None, "second_release")
            kind = "voluntary" if ready else "mandatory"
            emit(at, "released")
            release = expected[-1]
        elif choice == "work":
            _check(ready, "work_without_readiness")
            if not connected:
                _check(node == "A" and budget > 0 and view["policy"] == "bounded_local", "offline_work")
                budget -= 1
            if node == "B" and progressed is None:
                progressed = at
            completed += 1
            emit(at, "progress")
            if completed == len(cards):
                emit(at, "result")
                finished = at
        else:
            _check(choice == "wait" and ready, "invalid_choice")

    if accepted and node == "A":
        accept_b()  # B may have accepted at the observation cutoff without taking a step.
    _check(expected == unit["events"], "event_chain")
    return kind, release, accepted, progressed, finished


def _trace(report):
    _check(report["live"] is False and report["execution_authorized"] is False, "scope")
    end, deadline = report["manifest"]["end_ms"], report["manifest"]["deadline_ms"]
    unit = report["units"]["blue"]
    score = unit["score"]
    _check(not score["faults"] and not unit["conflicts"], "conflict")
    kind, release, accepted, progressed, finished = _events(unit, end)
    proposal, grant = _one(unit["proposals"]), _one(unit["grants"])
    if proposal is not None:
        _check(release and _stamp(proposal, end) > release["at_ms"], "proposal_time")
        _check(proposal == dict(at_ms=proposal["at_ms"], from_node="A", to_node="B",
                                release_seq=release["seq"], reason="sealed_release"), "proposal")
    if grant is not None:
        _check(proposal and _stamp(grant, end) >= proposal["at_ms"], "grant_time")
        _check(grant == dict(at_ms=grant["at_ms"], from_node="A", to_node="B", owner_epoch=2,
                             release_seq=release["seq"], completed=release["completed"],
                             values=release["values"]), "grant_checkpoint")
    if accepted is not None:
        _check(grant and accepted["at_ms"] > grant["at_ms"], "grant_before_acceptance")

    verified_ms = score["verified_ms"]
    _check(score["unit_id"] == "blue" and score["local_completed_ms"] == finished, "local_score")
    if verified_ms is not None:
        _check(type(verified_ms) is int and finished is not None
               and finished <= verified_ms <= end, "verification_time")
    verified = verified_ms is not None
    by_deadline = verified and finished <= deadline
    _check(score["verified"] is verified and score["by_deadline"] is by_deadline, "verdict")
    return dict(kind=kind, release_ms=release["at_ms"] if release else None,
                proposal=proposal is not None, proposal_ms=proposal["at_ms"] if proposal else None,
                grant=grant is not None, grant_ms=grant["at_ms"] if grant else None,
                accepted=accepted is not None, accepted_ms=accepted["at_ms"] if accepted else None,
                progressed=progressed is not None, progressed_ms=progressed,
                local_completed_ms=finished, verified=verified, verified_ms=verified_ms,
                by_deadline=by_deadline)


def trace(report: dict) -> dict:
    """Read a full Harness report; missing downstream events stay False/None.

    'verified' and 'by_deadline' refer to blue, even when no transfer occurred.
    'progressed' is the first B work step after accepting the A checkpoint.
    """
    try:
        return _trace(report)
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError("blue_trace_malformed") from error
