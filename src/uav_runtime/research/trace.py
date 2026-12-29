"""Offline replay of one fictional work unit. No arbitration, policy plugins or history."""
from __future__ import annotations

from collections import defaultdict

from .catalog import compact_digest


_KEY = {"experiment_id", "run_id", "task_id", "revision", "unit_id"}
_LINK = ("link_missing", "link_restored")
_LOCAL = ("accepted", "ack", "local_progress", "local_result", "local_failure", "cleanup_success")


def _text(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 128 and bool(value.strip())


def _integer(value, minimum=0) -> bool:
    return type(value) is int and value >= minimum


def _fields(row, required: set, *, manifest=None, optional=()) -> None:
    if not isinstance(row, dict) or not required <= row.keys():
        raise ValueError("trace_fields_invalid")
    extra = row.keys() - required - set(optional)
    if manifest is not None:
        # A single K is inherited. Never let a row override even part of it.
        for name in extra & _KEY:
            if type(row[name]) is not type(manifest[name]) or row[name] != manifest[name]:
                raise ValueError("trace_identity_mismatch")
        extra -= _KEY
    if extra:
        raise ValueError("trace_unexpected_field")


def _rows(value, limit=2048) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("trace_rows_invalid")
    return value


def _profile(trace: dict) -> dict:
    _fields(trace, {"schema", "mode", "manifest", "execution_authorized", "events",
                    "deliveries", "decision_views", "scorer_only"})
    if (trace["schema"] != "distributed-research-trace-v1"
            or trace["mode"] not in ("isolated_fake", "light_demo")
            or trace["execution_authorized"] is not False):
        raise ValueError("trace_profile_mismatch")
    m = trace["manifest"]
    ids = (_KEY - {"revision"}) | {"case_id", "initial_owner"}
    _fields(m, ids | {"seed", "revision", "owner_epoch", "source", "clock",
                      "disconnect_semantics", "algorithm_id", "history_id"})
    if (not all(_text(m[k]) for k in ids) or not _integer(m["seed"])
            or not _integer(m["revision"], 1) or not _integer(m["owner_epoch"], 1)
            or m["source"] != "fictional_logical_work" or m["clock"] != "relative_ms"
            or m["disconnect_semantics"] not in ("local_progress_possible", "pause_on_loss")
            or m["algorithm_id"] != "example-only" or m["history_id"] is not None):
        raise ValueError("trace_manifest_invalid")
    return m


def _events(rows: list, m: dict) -> dict:
    events = {}
    last = {}
    produced = set()
    for row in _rows(rows):
        kind = row.get("kind") if isinstance(row, dict) else None
        if kind not in _LINK + _LOCAL:
            raise ValueError("trace_event_unsupported")
        payload = {"subject"} if kind in _LINK else {"result_id"} if kind == "local_result" else set()
        ids = {"id", "node", "store_id"} | payload
        fields = ids | {"kind", "seq", "at_ms", "owner_epoch"}
        _fields(row, fields, manifest=m)
        if (not all(_text(row[k]) for k in ids) or not _integer(row["seq"], 1)
                or not _integer(row["at_ms"]) or not _integer(row["owner_epoch"], 1)
                or row["owner_epoch"] != m["owner_epoch"]
                or kind in _LINK and row["subject"] != m["initial_owner"]):
            raise ValueError("trace_event_invalid")
        event = {k: row[k] for k in fields}
        # The delivery table cannot disambiguate two records with the same id.
        if events.setdefault(row["id"], event) != event:
            raise ValueError("trace_event_id_conflict")
        source = event["node"], event["store_id"]
        key = source, event["seq"]
        if key not in produced:
            seq, at = last.get(source, (0, 0))
            if event["seq"] <= seq or event["at_ms"] < at:
                raise ValueError("trace_source_order_invalid")
            last[source] = event["seq"], event["at_ms"]
            produced.add(key)
    return events


def _inboxes(rows: list, events: dict, m: dict) -> dict:
    inboxes = defaultdict(list)
    for row in _rows(rows):
        _fields(row, {"observer", "event_id", "seen_ms"}, manifest=m)
        if not _text(row["observer"]) or not _text(row["event_id"]):
            raise ValueError("trace_delivery_invalid")
        inbox = inboxes[row["observer"]]
        event = events.get(row["event_id"])
        seen = row["seen_ms"]
        if (event is None or not _integer(seen) or seen < event["at_ms"]
                or inbox and seen < inbox[-1][0]):
            raise ValueError("trace_delivery_invalid")
        inbox.append((seen, event))
    return inboxes


def _facts(events: list, owner: str, *, local=False) -> dict:
    """Only the supplied records exist here; neither a catalog of future ids nor a scorer."""
    streams = defaultdict(dict)
    stores = defaultdict(set)
    conflicts, failures, terminal, links = set(), [], [], {}
    accepted = None
    last_owner_index = -1
    duplicates = 0
    for index, event in enumerate(events):
        node, store, seq = event["node"], event["store_id"], event["seq"]
        stores[node].add(store)
        source = streams[node, store]
        if seq in source:
            previous = source[seq]
            if dict(previous, id=event["id"]) == event:
                duplicates += 1
            else:
                conflicts.update((previous["id"], event["id"]))
            continue
        source[seq] = event
        kind = event["kind"]
        if kind in _LINK:
            stream = node, store
            if not local and (stream not in links or seq > links[stream][0]):
                links[stream] = (seq, kind, index)
            continue
        if node != owner:
            conflicts.add(event["id"])
            continue
        last_owner_index = index
        if kind == "accepted":
            accepted = event
        elif kind == "local_result":
            terminal.append(event)
        elif kind == "local_failure":
            failures.append(event["id"])

    if (accepted and terminal and accepted["store_id"] == terminal[0]["store_id"]
            and accepted["seq"] > terminal[0]["seq"]):
        conflicts.update((accepted["id"], terminal[0]["id"]))
    if len(terminal) > 1 or terminal and failures:
        conflicts.update(failures)
        conflicts.update(event["id"] for event in terminal)
    watermarks = []
    for (node, store), source in sorted(streams.items()):
        mark = 0
        while mark + 1 in source and source[mark + 1]["id"] not in conflicts:
            mark += 1
        changed = len(stores[node]) > 1
        watermarks.append({"node": node, "store_id": store, "watermark": mark,
                           "max_seq": max(source), "store_changed": changed,
                           "gap": changed or mark < max(source)})
    lost = any(kind == "link_missing" for _, kind, _ in links.values())
    if conflicts:
        state = "conflict"
    elif lost and not any(s["store_changed"] for s in watermarks):
        state = "unknown"
    elif (any(stream["gap"] for stream in watermarks)
          or any(index >= last_owner_index for _, _, index in links.values())):
        state = "reconciling"
    elif not accepted:
        state = "unknown"
    elif terminal or failures:
        state = "reported_terminal"
    else:
        state = "known"
    result = terminal[0] if state == "reported_terminal" and terminal else {}
    return {"ownership": state, "streams": watermarks, "duplicates": duplicates,
            "conflict_ids": sorted(conflicts), "failures": failures, "lost": lost,
            "result_id": result.get("result_id"), "result_event_id": result.get("id")}


def _decide(m: dict, observer: str, cut: int, prefix: list) -> dict:
    """This fixed example policy receives no full trace, expected output or hidden event index."""
    visible = [event for _, event in prefix]
    facts = _facts(visible, m["initial_owner"])
    state = facts["ownership"]
    proposal = "none" if state in ("known", "reported_terminal") else "wait"
    if state == "unknown" and facts["lost"] and m["initial_owner"] != "B":
        proposal = "suggest_B"
    digest = compact_digest({"manifest": m, "observer": observer, "cut_ms": cut, "receipts": prefix})
    return dict(facts, input_sha256=digest, observer=observer, cut_ms=cut, proposal=proposal,
                visible_ids=list(dict.fromkeys(e["id"] for e in visible)), active_owner_change=False)


def _views(rows: list, inboxes: dict, m: dict) -> list:
    views = []
    for row in _rows(rows, limit=64):
        _fields(row, {"observer", "cut_ms", "visible_ids", "proposal", "ownership",
                      "active_owner_change"}, manifest=m)
        observer, cut = row["observer"], row["cut_ms"]
        if not _text(observer) or not _integer(cut) or row["active_owner_change"] is not False:
            raise ValueError("trace_view_invalid")
        prefix = [receipt for receipt in inboxes.get(observer, ()) if receipt[0] <= cut]
        view = _decide(m, observer, cut, prefix)
        if row["visible_ids"] != view["visible_ids"]:
            raise ValueError("trace_visibility_mismatch")
        if row["ownership"] != view["ownership"] or row["proposal"] != view["proposal"]:
            raise ValueError("trace_decision_mismatch")
        views.append(view)
    if not views:
        raise ValueError("trace_view_required")
    return views


def _claim(event: dict) -> tuple:
    # K, epoch and owner already checked. An identical retransmission may carry a new id.
    return event["store_id"], event["seq"], event["at_ms"], event["result_id"]


def _score(ledger: dict, m: dict, events: dict) -> dict:
    """Earliest independent verification for each matching local claim; never a policy input."""
    _fields(ledger, {"verified_results"}, optional={"expected"})
    verified = {}
    for row in _rows(ledger["verified_results"]):
        _fields(row, {"event_id", "result_id", "verified_ms"}, manifest=m, optional={"owner_epoch"})
        if not _text(row["event_id"]) or not _text(row["result_id"]):
            raise ValueError("trace_verification_invalid")
        event = events.get(row["event_id"])
        instant = row["verified_ms"]
        epoch = row.get("owner_epoch", m["owner_epoch"])
        if (not event or event["kind"] != "local_result" or event["result_id"] != row["result_id"]
                or event["node"] != m["initial_owner"] or not _integer(epoch, 1)
                or epoch != event["owner_epoch"] or not _integer(instant) or instant < event["at_ms"]):
            raise ValueError("trace_verification_invalid")
        claim = _claim(event)
        if claim not in verified or instant < verified[claim]["verified_ms"]:
            verified[claim] = {"event_id": event["id"], "result_id": event["result_id"],
                               "at_ms": event["at_ms"], "verified_ms": instant}
    return verified


def review_trace(trace: dict) -> dict:
    """Recompute a bounded sample, not formal metrics, real execution or authenticated evidence."""
    m = _profile(trace)
    events = _events(trace["events"], m)
    inboxes = _inboxes(trace["deliveries"], events, m)
    views = _views(trace["decision_views"], inboxes, m)
    # The scorer runs only after every decision. No lookahead even for a missing local report.
    ledger = trace["scorer_only"]
    verified = _score(ledger, m, events)
    counts = []
    for view in views:
        event = events.get(view["result_event_id"])
        match = verified.get(_claim(event)) if event else None
        counts.append(int(match is not None and match["verified_ms"] <= view["cut_ms"]))
    local = _facts(list(events.values()), m["initial_owner"], local=True)
    final = {obs: _facts([e for _, e in inboxes.get(obs, ())], m["initial_owner"])
             for obs in sorted(set(inboxes) | {v["observer"] for v in views})}
    result = events.get(local["result_event_id"])
    closed = (result is not None and _claim(result) in verified
              and all(final[v["observer"]]["result_id"] == result["result_id"] for v in views))
    metrics = {"count_by_cut": counts, "verified_final": int(closed),
               "duplicates": sum(v["duplicates"] for v in final.values()),
               "owner_changes": 0, "stopped_at_loss": None}
    if "expected" in ledger and compact_digest(ledger["expected"]) != compact_digest(metrics):
        raise ValueError("trace_expected_mismatch")
    return dict(metrics, scope="fictional_logical_work", disconnect_semantics=m["disconnect_semantics"],
                views=views, final_by_observer=final, local=local, failures=local["failures"],
                result_events=list(verified.values()), execution_authorized=False, live=False)
