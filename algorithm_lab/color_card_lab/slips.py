"""Receipt-processing slips in the fictional, single-threaded color-card lab.

Each window [start_ms, stop_ms) is evaluated at the worker receive tick, not
the send or queue time. A matched receipt is ignored, not deferred. Delivery,
bytes, retransmissions and the ground ledger are still the pinned simulator's.
"""
from harness import Harness


def _windows(rows):
    if not isinstance(rows, list):
        raise ValueError("invalid_slip_list")
    windows = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError("invalid_slip_window")
        node, start, stop = row
        if (node not in ("A", "B", "C") or type(start) is not int or type(stop) is not int
                or not 0 <= start < stop):
            raise ValueError("invalid_slip_window")
        windows.append([node, start, stop])
    return windows


def run_case(h: Harness, cfg: dict, choose=None) -> dict:
    """Run on a dedicated Harness only. Never pass the windows to the policy."""
    config = cfg.copy()
    windows = _windows(config.pop("slips", []))
    if not windows:
        return h.run(config, choose)
    if h._lock.locked():
        raise RuntimeError("harness_busy")

    lab = h._lab
    original = lab.LabLink
    skipped = []

    class SlipLink(original):
        def receive(self, now_ms):
            kept = []
            for src, dst, msg in super().receive(now_ms):
                if (src == "G" and msg["kind"] == "ack"
                        and any(dst == node and start <= now_ms < stop for node, start, stop in windows)):
                    # One entry per delivered copy, even when two windows match.
                    skipped.append(dict(received_ms=now_ms, src=src, dst=dst, kind="ack",
                                        sent_ms=msg["sent_ms"], unit_id=msg["unit_id"],
                                        stream=msg["stream"], watermark=msg["watermark"],
                                        sha256=lab.compact_digest(msg)))
                else:
                    kept.append((src, dst, msg))
            return kept

    try:
        lab.LabLink = SlipLink
        report = h.run(config, choose)
    finally:
        lab.LabLink = original

    # Preserve the identity used inside the simulator; relabel only the output.
    m = report["manifest"]
    m.setdefault("wire_run_id", m["run_id"])
    m.setdefault("wire_policy", m["policy"])
    m["slips"] = windows
    m["run_id"] = "slips-" + lab.compact_digest([m["run_id"], windows])
    report["schema"] = "color-card-receipt-slips-v1"
    report["transport"]["slipped_acks"] = skipped
    report["transport"]["slipped_ack_count"] = len(skipped)
    return report
