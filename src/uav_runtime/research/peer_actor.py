"""A cooperative sorting station or a read-only-after-recovery card collector."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

from . import peer_protocol as p
from .catalog import compact_digest
from .process_link import LocalHub, exchange
from .process_store import Journal
from .safe_json import decode_object


def station():
    return dict(work=[], released=None, accepted=None, promise=None, ack=False,
                offline_done=False, online=False, last_contact=None, contact_seq=0, active=False)


class Actor:
    def __init__(self, config, journal):
        self.spec = config["spec"]
        self.node, self.boot = config["node"], config["boot_id"]
        self.root, self.origin = Path(config["root"]), config["origin_ns"]
        self.token, self.fault = config["token"], config["crash_at"]
        self.db = journal
        prior = self.db.last
        p.require(bool(prior) != config["create"], "empty_store")
        old = prior["state"] if prior else None
        if self.node == "G":
            self.state = p.ground(old)
            p.reconcile(self.spec, self.state["reports"])
        else:
            self.state = old or station()
            self.state["online"] = False
            progress = self.progress()
            deal = self.state["released" if self.node == "A" else "accepted"]
            p.require(deal == progress["deal"], "inconsistent_recovery")
        self.save("boot")

    def now(self):
        return (time.monotonic_ns() - self.origin) // 1_000_000

    def save(self, kind, **record):
        self.state["record"] = record
        return self.db.append(self.now(), self.boot, kind, self.state)

    def progress(self):
        return p.validate_report(self.spec, p.report(self.spec, self.node, self.state["work"]))

    def announce(self, port):
        # The only shared address-book data. No station reads any other DB.
        path = self.root / self.node / "endpoint.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(boot=self.boot, port=port)), encoding="utf-8")
        temp.replace(path)

    def send(self, target, body):
        try:
            address = decode_object((self.root / target / "endpoint.json").read_bytes())
        except (FileNotFoundError, PermissionError):
            return None
        msg = dict(run_id=self.spec["run_id"], src=self.node, boot=self.boot,
                   dst=target, target_boot=address["boot"], body=body)
        reply = exchange(address["port"], self.token, msg, timeout=0.065 if target == "G" else 0.18)
        if not reply or reply.get("for") != compact_digest(msg) or reply.get("boot") != address["boot"]:
            return None
        return None if "refused" in reply["body"] else reply["body"]

    def receive(self, msg):
        try:
            answer = self.handle(msg)
        except (p.Refused, KeyError, TypeError, IndexError) as exc:
            # A delayed/malformed request is not a reason to kill a station.
            # Storage failures must still propagate.
            self.save("refused", reason=str(exc), request_digest=compact_digest(msg))
            answer = {"refused": True}
        return {"for": compact_digest(msg), "boot": self.boot, "body": answer}

    def handle(self, msg):
        p.require(msg["run_id"] == self.spec["run_id"] and msg["dst"] == self.node
                  and msg["target_boot"] == self.boot, "wrong_session")
        body, src = msg["body"], msg["src"]
        if self.node == "G":
            p.require(src == body["node"] and src in p.PRIMARY, "wrong_reporter")
            status = p.ingest(self.spec, self.state, body)
            row = self.save("receive", source=src, sender=msg["boot"], status=status, packet=body)
            answer = dict(status=status, started=len(self.state["fresh"]) == 3,
                          head=row["sha256"], seq=row["seq"], at=row["at_ms"])
        else:
            p.require(src == "A" and self.node in ("B", "C"), "wrong_peer")
            answer = self.peer_request(body, msg["boot"])
        return answer

    def peer_request(self, body, sender):
        s = self.state
        if body["kind"] == "ask":
            question = body["offer"]
            p.require(sender == question["boot"] and not s["accepted"], "unexpected_question")
            finished = self.progress()["count"] == p.LENGTH[p.PRIMARY[self.node]]
            reply = p.bid(self.spec, self.node, self.boot, self.now(), question, finished)
            # Only one possible source, one open round at a time. A never
            # opens another round after committing a directed release.
            s["promise"] = reply
            self.save("bid", offer=question, reply=reply)
            return reply
        p.require(body["kind"] == "deliver", "unknown_message")
        deal, now = body["deal"], self.now()
        fresh = p.accept(self.spec, self.node, deal, s["promise"], s["accepted"], now)
        if fresh:
            s.update(accepted=deal, offline_done=False)
            s["work"].append(dict(kind="accept", at=now, boot=self.boot, deal=deal))
            row = self.save("accept", sender=sender)
            if self.fault == "accept":
                os._exit(75)  # durable acceptance, no reply
        else:
            row = self.save("duplicate", sender=sender)
        return dict(accepted_id=compact_digest(deal), duplicate=not fresh, head=row["sha256"])

    def upload(self):
        s = self.state
        packet = p.report(self.spec, self.node, s["work"])
        reply = self.send("G", packet)
        if reply:
            p.require(reply["status"] in ("duplicate", "updated")
                      and reply["seq"] > s["contact_seq"] and reply["at"] <= self.now(), "ground_refused")
            s.update(online=True, active=s["active"] or reply["started"],
                     last_contact=reply["at"], contact_seq=reply["seq"])
            self.save("contact", receipt=reply)
        elif s["online"]:
            s["online"] = False
            self.save("no_reply")

    def negotiate(self, now):
        s = self.state
        question = p.offer(self.spec, self.boot, now, [e["value"] for e in s["work"]])
        self.save("ask", offer=question)
        bids = {n: self.send(n, dict(kind="ask", offer=question)) for n in ("B", "C")}
        now = self.now()
        if now - question["at"] > 1600 or any(
                not b or not b["finished"] or now - b["at"] > 400 for b in bids.values()):
            self.save("pending", offer=question, bids=bids)
            return
        if p.choose(self.spec, question, bids, now) is None:
            s["offline_done"] = True
            self.save("no_capacity", offer=question, bids=bids, decision_ms=now)
            return
        deal = p.release(self.spec, question, bids, now)
        s.update(released=deal, offline_done=True)
        s["work"].append(dict(kind="release", at=now, boot=self.boot, deal=deal))
        self.save("release")
        if self.fault == "release":
            os._exit(74)  # no delivery until A reopens its store

    def deliver(self):
        deal = self.state["released"]
        self.save("send", transfer_id=compact_digest(deal))
        reply = self.send(deal["successor"], dict(kind="deliver", deal=deal))
        if reply and reply["accepted_id"] == compact_digest(deal):
            self.state["ack"] = True
            self.save("ack", reply=reply)
        else:
            self.save("unconfirmed")

    def step(self):
        s, now = self.state, self.now()
        if not s["active"]:
            return
        if s["released"]:
            if not s["ack"]:
                self.deliver()
            return
        counts = self.progress()
        if s["accepted"]:
            unit, epoch = "blue", 2
            done = len(s["accepted"]["offer"]["checkpoint"]) + counts["extra"]
            budget = self.spec["capacities"][self.node] - counts["extra"]
        else:
            unit, epoch, done = p.PRIMARY[self.node], 1, counts["count"]
            budget = (2 if self.node == "A" else p.LENGTH[unit]) - counts["spent"]
        if done == p.LENGTH[unit]:
            return
        view = dict(node=self.node, unit_id=unit, owner_epoch=epoch, completed=done,
                    total=p.LENGTH[unit], local_ready=True, offline_budget=budget,
                    connected=now - s["last_contact"] <= p.FRESH_MS, policy="bounded_local")
        if p.decide(view) == "work":
            s["work"].append(dict(kind="sort", boot=self.boot, at=now, view=view,
                                  last_contact=s["last_contact"], value=p.value(unit, done)))
            s["offline_done"] = done + 1 == p.LENGTH[unit]
            self.save("sort")
        elif not s["offline_done"]:
            if self.node == "A" and self.spec["negotiate"]:
                self.negotiate(now)
            else:
                s["offline_done"] = True
                self.save("wait", view=view)

    def run(self):
        with LocalHub(self.token) as hub:
            self.announce(hub.port)
            upload_at = step_at = 0
            while not (self.root / "STOP").exists():
                p.require(self.now() < 85000, "trial_deadline")
                if self.node != "G":
                    if self.now() >= upload_at:
                        self.upload()
                        upload_at = self.now() + 130
                    if self.now() >= step_at:
                        self.step()
                        step_at = self.now() + 260
                hub.poll(self.receive, timeout=0.035)


if __name__ == "__main__":
    config = decode_object(sys.stdin.buffer.read(), research_only=True)
    identity = p.binding(config["spec"], config["node"])
    with Journal(Path("journal.db"), identity, create=config["create"]) as store:
        Actor(config, store).run()
