"""Observation hooks for a pre-confirmation experiment in the pinned sorting lab.

No second clock, queue or grants. Only the original LabLink transmits notes;
the agent receives no loss profile, future deliveries or internal link log.
A dedicated Harness and a fresh agent are required for each serial rehearsal.
"""
from types import SimpleNamespace

from harness import Harness
from slips import run_case


def run_confirm(h: Harness, cfg: dict, agent) -> dict:
    """Run the vendor loop once. The agent's own identity labels the report."""
    if h._lock.locked():
        raise RuntimeError("harness_busy")
    if cfg.get("policy") != "bounded_local" or not callable(agent):
        raise ValueError("bounded_card_policy_required")

    lab = h._lab
    link_type, ground_type, worker_type = lab.LabLink, lab.Ground, lab.Worker
    snapshot = lab._snapshot
    keys = {}

    class Link(link_type):
        def receive(self, now_ms):
            # This is the same serializer and packet numbering used by receipts.
            # The index is for the audit trail, not evidence of delivery.
            def send(now, src, dst, msg):
                if now != now_ms or msg.get("kind") != "card_note":
                    raise ValueError("invalid_card_note")
                self.send(now, src, dst, msg)
                return len(self.log) - 1

            agent.tick(now_ms, SimpleNamespace(send=send))
            regular = []
            for src, dst, msg in super().receive(now_ms):
                if msg["kind"] == "card_note":
                    agent.deliver(now_ms, src, dst, msg)
                else:
                    regular.append((src, dst, msg))
            return regular

    class Ground(ground_type):
        def __init__(self, unit_id, key, cards):
            super().__init__(unit_id, key, cards)
            if unit_id in ("blue", "green"):
                keys[unit_id] = self.key
                if len(keys) == 2:
                    agent.bind(keys["blue"], keys["green"])

        def consider(self, now, peer):
            super().consider(now, peer)
            def summary(ledger):
                return dict(ledger.view(now), key=ledger.key,
                            terminal_sealed_ms=ledger.terminal_sealed_ms)

            agent.review(now, summary(self), summary(peer))

    class Worker(worker_type):
        def upload(self, now, link):
            super().upload(now, link)
            if self.node == "B" and self.unit_id == "green":
                agent.desk(now, dict(key=self.key, finished=self.events[-1]["kind"] == "result",
                                     fresh=self.connected(now)))

    def observe(worker, ground, now):
        # The first snapshot follows all uploads, feedback and background traffic.
        # Unlike _background this also runs on the final read-only tick.
        if ground.unit_id == "blue":
            agent.finish(now)
        return snapshot(worker, ground, now)

    try:
        lab.LabLink, lab.Ground, lab.Worker = Link, Ground, Worker
        lab._snapshot = observe
        return run_case(h, cfg, agent)
    finally:
        lab.LabLink, lab.Ground, lab.Worker = link_type, ground_type, worker_type
        lab._snapshot = snapshot
