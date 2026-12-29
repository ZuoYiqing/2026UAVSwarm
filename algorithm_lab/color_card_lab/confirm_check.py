"""Read-only audit of the offline card precheck. Never consumes diagnostic events.

Rebuild delivered messages, not merely sender intent. This is a cross-check of
saved evidence, not authentication of its origin or a new grant authority.
"""
import json

from experience import digest
from transfer_metrics import trace


_PATH = (("offer", "A", "G"), ("ask", "G", "B"), ("ready", "B", "G"), ("confirm", "G", "A"))
_TTL = 1600
_FRESH = 400


def _need(ok, why):
    if not ok:
        raise ValueError("card_confirm_" + why)


def _time(value, end):
    _need(type(value) is int and 0 <= value <= end and value % 100 == 0, "timestamp")
    return value


def _bytes(message):
    return len(json.dumps(message, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False).encode())


def _packet(row, index, message, src, dst, end):
    sent = _time(message["sent_ms"], end)
    _need((row["index"], row["src"], row["dst"], row["sent_ms"]) == (index, src, dst, sent),
          "wrong_route_or_send")
    _need(row["sha256"] == digest(message) and row["bytes"] == _bytes(message), "wire_mismatch")
    due, seen = row["due_ms"], row["seen_ms"]
    _need(type(due) is list and type(seen) is list, "bad_delivery")
    if row["drop_reason"] is not None:
        _need(not seen, "dropped_but_seen")
    else:
        _need(1 <= len(due) <= 2 and all(type(t) is int and t > sent for t in due)
              and due == sorted(set(due)), "bad_due_times")
        # Link.receive is called once per 100 ms tick; copies are not new sends.
        _need(seen == [((t + 99) // 100) * 100 for t in due if t <= end], "unproven_delivery")
    return [_time(t, end) for t in seen]


def _green(report, at):
    frame = report["frames"][at // 100]
    _need(frame["at_ms"] == at, "missing_green_frame")
    green, = (row for row in frame["units"] if row["unit_id"] == "green")
    return green


def _desk_ready(report, at):
    green = report["units"]["green"]
    results = [e for e in green["events"] if e["kind"] == "result"]
    _need(len(results) == 1 and results[0]["node"] == "B" and results[0]["at_ms"] <= at
          and results[0]["completed"] == len(green["cards"])
          and results[0]["values"] == [c % 3 for c in green["cards"]], "green_unfinished")
    # Search only the 400 ms freshness window. ACK watermark is G's contiguous
    # green log at send time. Slips ignore received ACKs; receipt is not contact.
    slips = report["manifest"].get("slips", [])
    for i, packet in enumerate(report["transport"]["log"]):
        sent = packet["sent_ms"]
        if not (at - _FRESH <= sent < at and packet["src"] == "G" and packet["dst"] == "B"):
            continue
        ack = dict(key=green["key"], unit_id="green", store_id="G-0", sent_ms=sent,
                   kind="ack", stream="B-1", watermark=_green(report, sent)["ground"]["watermark"])
        if packet["sha256"] != digest(ack):
            continue
        receipts = _packet(packet, i, ack, "G", "B", report["manifest"]["end_ms"])
        if any(t <= at and not any(n == "B" and start <= t < stop for n, start, stop in slips)
               for t in receipts):
            return
    raise ValueError("card_confirm_stale_green_ack")


def _eligible(v):
    return ((v["node"], v["unit_id"], v["owner_epoch"]) == ("A", "blue", 1)
            and v["local_ready"] and not v["connected"] and v["policy"] == "bounded_local"
            and 0 < v["offline_budget"] < v["total"] - v["completed"]
            and v["total"] - v["completed"] > 3)


def _ground_ready(report, at):
    green = report["units"]["green"]
    blue = report["units"]["blue"]
    verified = green["score"]["verified_ms"]
    _need(not green["conflicts"] and green["score"]["verified"] and type(verified) is int
          and verified <= at and _green(report, at)["ground"]["status"] == "reported_terminal",
          "unsealed_green")
    card, = (u for u in report["frames"][at // 100]["units"] if u["unit_id"] == "blue")
    g = card["ground"]
    _need(g["node"] == "A" and g["owner_epoch"] == 1 and g["status"] != "reported_terminal"
          and not blue["conflicts"] and not any(e["kind"] in ("released", "result")
              and e["node"] == "A" and e["seq"] <= g["watermark"] for e in blue["events"]),
          "blue_already_closed")


def _verify(report):
    transfer = trace(report)
    blue, green = report["units"]["blue"], report["units"]["green"]
    notes = report["precheck"]
    mode, sent = notes["mode"], notes["sent"]
    _need(mode in ("gate", "traffic", "combined") and notes["key"] == blue["key"]
          and notes["green_key"] == green["key"] and blue["key"] != green["key"], "identity")
    _need(type(sent) is list and len(sent) <= len(_PATH), "count")
    end = report["manifest"]["end_ms"]
    log = report["transport"]["log"]
    opening, previous, ready_at = None, -1, None
    seen = []
    total = 0
    for i, note in enumerate(sent):
        phase, src, dst = _PATH[i]
        index, msg = note["index"], note["message"]
        _need(type(index) is int and previous < index < len(log), "send_index")
        previous = index
        at = _time(msg["sent_ms"], end)
        if i == 0:
            opening = at
            steps = blue["decisions"]
            j, = (n for n, step in enumerate(steps) if step["at_ms"] == opening)
            v = steps[j]["view"]
            _need(j >= 1 and steps[j-1]["at_ms"] == opening - 400
                  and not steps[j-1]["view"]["connected"]
                  and (j == 1 or steps[j-2]["view"]["connected"]) and _eligible(v), "opening")
            count = v["completed"]
            offer_id = digest([blue["key"], green["key"], 1, "A", "B", opening, count])
        elif phase == "ready":
            _need(seen and min(seen) <= at and at % 200 == 0, "ready_without_ask")
            _desk_ready(report, at)
            ready_at = at
        else:
            _need(at in seen, "ground_without_receipt")
            if phase == "confirm":
                _need(at - ready_at <= _FRESH, "expired_ready")
                _ground_ready(report, at)
        _need(at < end and 0 <= at - opening <= _TTL, "expired_offer")
        expected = dict(kind="card_note", phase=phase, key=blue["key"], green_key=green["key"],
                        owner="A", peer="B", epoch=1, offer_id=offer_id, opened_ms=opening,
                        completed=count, sent_ms=at, ready_ms=ready_at)
        _need(msg == expected and digest(msg) == digest(expected), "wrong_note")
        seen = _packet(log[index], index, msg, src, dst, end)
        _need(sum(row["sha256"] == log[index]["sha256"] for row in log) == 1, "repeated_send")
        total += log[index]["bytes"]

    confirmed = len(sent) == 4
    delivery = min(seen) if confirmed and seen else None
    active = transfer["kind"] == "voluntary"
    if active:
        released = transfer["release_ms"]
        _need(mode != "traffic" and delivery is not None and delivery <= released
              and released - ready_at <= _FRESH and released - opening <= _TTL,
              "unconfirmed_release")
        step, = (d for d in blue["decisions"] if d["at_ms"] == released)
        _need(_eligible(step["view"]) and step["view"]["completed"] >= count, "release_ineligible")
    return dict(note_count=len(sent), note_bytes=total, offered=bool(sent), asked=len(sent) >= 2,
                ready=len(sent) >= 3, confirmed=confirmed, delivered=delivery is not None,
                delivered_ms=delivery, consumed=active, transfer=transfer)


def verify(report: dict) -> dict:
    """Count all four hops separately, including packets lost or delivered too late.

    Delivery is not consumption. Ownership and verified completion are taken
    only from the independently checked transfer funnel, never precheck.events.
    """
    try:
        return _verify(report)
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise ValueError("card_confirm_malformed") from error
