"""Optional receipt precheck for independent *fictional card* workers.

V3 algorithm source 3d4e240, memory_v2.json.tables.memory. Only one
supported bin chooses release. No policy sees the test case or another DB.
"""
from __future__ import annotations

from .catalog import compact_digest
from .lab_protocol import FRESH_MS

SCHEMA = "independent-cards-precheck-v1"
CASES = ("gate-baseline", "gate-normal", "gate-dark", "gate-cancel", "gate-restart")
TRANSFER = ("gate-normal", "gate-restart")
OFFER_MS = 1600
SLIP_MS = 3400
PHASES = ("offer", "ask", "ready", "confirm")


def configure(binding, case, keys):
    # No green workload or progress is provisioned to A, only its identity.
    binding.update(schema=SCHEMA, blue_key=keys["blue"], green_key=keys["green"],
                   precheck=case != "gate-baseline")
    if binding["node"] == "A":
        binding.update(budget=2, slip_ms=0 if case == "gate-dark" else SLIP_MS)


def slipped(binding, worker, received):
    """Only the plain ACK is skipped, measured from local progress event six."""
    return (binding["node"] == "A" and len(worker.values) >= 6
            and 0 <= received - worker.events[6]["at_ms"] < binding["slip_ms"])


def _same(a, b):
    return compact_digest(a) == compact_digest(b)


def _id(m):
    return compact_digest([m[k] for k in ("blue", "green", "owner_epoch", "a_boot",
                                          "g_boot", "opened_ms", "completed")])


def valid(m, phase, keys, now):
    if phase not in PHASES or not isinstance(m, dict):
        return False
    i = PHASES.index(phase)
    times = ("opened_ms", "ask_ms", "ready_ms", "confirm_ms")[:i+1]
    required = {"blue", "green", "owner_epoch", "a_boot", "g_boot", "completed",
                "offer_id", "phase", *times}
    if i:
        required.add("b_boot")
    if (m.keys() != required or m["phase"] != phase or (m["blue"], m["green"]) != keys
            or not all(isinstance(m[k], str) and len(m[k]) == 32 for k in required if k.endswith("_boot"))
            or type(m["owner_epoch"]) is not int or m["owner_epoch"] != 1
            or type(m["completed"]) is not int or not 0 <= m["completed"] < 9
            or m["offer_id"] != _id(m)):
        return False
    ts = [m[k] for k in times] + [now]
    return (all(type(t) is int and t >= 0 for t in ts) and ts == sorted(ts)
            and now <= m["opened_ms"] + OFFER_MS
            and (i < 2 or now <= m["ready_ms"] + FRESH_MS))


def _extends(message, parent):
    return parent is not None and all(_same(v, message.get(k)) for k, v in parent.items() if k != "phase")


def _eligible(worker):
    # Rebuild the one-shot local streak from durable decisions. The previous
    # view must be the FIRST missed working beat, not two dropped packets.
    ds = worker.decisions
    return (bool(ds) and all(d["view"]["connected"] for d in ds[:-1])
            and not ds[-1]["view"]["connected"] and ds[-1]["decision"] == "work")


class Gate:
    """Each process has its own instance. Notes never mutate a receipt cursor."""

    def __init__(self, binding, boot, prior=None):
        self.keys = binding["blue_key"], binding["green_key"]
        self.boot = boot
        self.enabled = binding["precheck"]
        self.node = binding["node"]
        self.state = {}
        if prior is not None and self.node != "G":
            # A restarted process must not replay or re-open a pending offer.
            # A committed release remains final even without a ground ACK.
            self.state = dict(prior)
            self.state.setdefault("closed", "reboot")

    def observe_boot(self, peer):
        st = self.state
        root = st.get("offer") or st.get("ask")
        if root and root["g_boot"] != peer:
            st.setdefault("closed", "ground_reboot")

    def pending(self, now):
        """Only the two workers with an outstanding note need faster service."""
        st = self.state
        root = st.get("offer") or st.get("ask")
        return (root is not None and now <= root["opened_ms"] + OFFER_MS and "closed" not in st and
                (self.node == "A" and "offer" in st and "confirm" not in st
                 or self.node == "B" and "ask" in st and "sent_ms" not in st))

    def step(self, w, now, ready=True):
        st = self.state
        if (not self.enabled or (w.node, w.unit_id, w.epoch) != ("A", "blue", 1)
                or "closed" in st or w.events[-1]["kind"] in ("released", "result")):
            return w.step(now, ready=ready)
        left = len(w.cards) - len(w.values)
        eligible = (ready and w.policy == "bounded_local" and not w.connected(now)
                    and left > 3 and 0 < w.budget < left)
        if "offer" not in st:
            if not eligible or not _eligible(w):
                return w.step(now, ready=ready)
            st["offer"] = dict(blue=self.keys[0], green=self.keys[1], owner_epoch=1,
                               a_boot=self.boot, g_boot=st["last_ground"], opened_ms=now,
                               completed=len(w.values), phase="offer")
            st["offer"]["offer_id"] = _id(st["offer"])
        offer, reply = st["offer"], st.get("confirm")
        if not eligible or len(w.values) < offer["completed"]:
            st["closed"] = "withdrawn" if ready else "mandatory"
            return w.step(now, ready=ready)
        if reply is not None:
            if (not valid(reply, "confirm", self.keys, now) or not _extends(reply, offer)
                    or reply["a_boot"] != self.boot or reply["g_boot"] != st["last_ground"]):
                st["closed"] = "expired_or_mismatched"
                return w.step(now, ready=ready)
            st.update(closed="consumed", release_ms=now, owner_boot=self.boot,
                      green_key=self.keys[1], release_ground=st["last_ground"])
            choice = "release"
        elif now >= offer["opened_ms"] + OFFER_MS:
            st["closed"] = "timed_out"
            return w.step(now, ready=ready)
        elif w.budget == 1:
            choice = "wait"
        else:
            return w.step(now, ready=ready)
        # Only the two V3 interventions on top of B: reserve the final credit,
        # or voluntarily seal. Neither pretends the local capability was lost.
        view = dict(node="A", unit_id="blue", owner_epoch=1, total=len(w.cards),
                    completed=len(w.values), local_ready=True, offline_budget=w.budget,
                    connected=False, policy=w.policy)
        w.decisions.append(dict(at_ms=now, view=view, input_sha256=compact_digest(view), decision=choice))
        w.decision = choice
        if choice == "release":
            w.record(now, "released")

    def outgoing(self, w, now):
        st = self.state
        if not self.enabled or "closed" in st or "sent_ms" in st:
            return None
        if self.node == "A" and "offer" in st:
            message = st["offer"]
            if not valid(message, "offer", self.keys, now):
                return None
        elif self.node == "B" and "ask" in st:
            if (not valid(st["ask"], "ask", self.keys, now)
                    or w.events[-1]["kind"] != "result" or not w.connected(now)):
                return None
            message = st["ready"] = dict(st["ask"], phase="ready", ready_ms=now)
        else:
            return None
        st["sent_ms"] = now  # one attempt, including a lost request
        return message

    def receive(self, message, peer, now):
        self.observe_boot(peer)
        st = self.state
        st["last_ground"] = peer
        phase = {"A": "confirm", "B": "ask"}.get(self.node)
        if (not self.enabled or not message or "closed" in st or phase in st
                or not valid(message, phase, self.keys, now) or message["g_boot"] != peer):
            return
        if phase == "ask" and message["b_boot"] == self.boot:
            st["ask"] = message
        elif (phase == "confirm" and message["a_boot"] == self.boot
              and "sent_ms" in st and _extends(message, st["offer"])):
            st["confirm"] = message
        else:
            return
        st["received_ms"] = now

    def route(self, peer, boot, message, ledgers, now):
        """G: poll replies are unicast. A fresh green seal alone is NOT a ready."""
        st = self.state
        if not self.enabled or "closed" in st:
            return None
        if "offer" in st and peer == "A" and boot != st["offer"]["a_boot"]:
            st["closed"] = "owner_reboot"
            return None
        if "ask" in st and peer == "B" and boot != st["ask"]["b_boot"]:
            st["closed"] = "peer_reboot"
            return None
        if message is not None:
            phase = {"A": "offer", "B": "ready"}.get(peer)
            if (not valid(message, phase, self.keys, now) or message["g_boot"] != self.boot
                    or phase in st or message[peer.lower() + "_boot"] != boot):
                return None
            if phase == "ready" and not _extends(message, st.get("ask")):
                return None
            st[phase] = message
            st[phase + "_received_ms"] = now
        offer = st.get("offer")
        if not offer or not valid(offer, "offer", self.keys, now):
            return None
        if peer == "B" and "ask" not in st:
            st["ask"] = dict(offer, phase="ask", b_boot=boot, ask_ms=now)
            return st["ask"]
        if "ready" not in st or "confirm" in st:
            return None
        blue, green = ledgers["blue"], ledgers["green"]
        if (not valid(st["ready"], "ready", self.keys, now)
                or (blue.key, green.key) != self.keys or blue.conflicts or blue.grants
                or (blue.current.node, blue.current.epoch) != ("A", 1)
                or blue.terminal_sealed_ms is not None or not blue.current.aligned()
                or blue.current.log[-1]["kind"] not in ("accepted", "progress")
                or green.terminal_sealed_ms is None or green.terminal_sealed_ms > now
                or green.view(now)["status"] != "reported_terminal"
                or (green.current.node, green.current.epoch) != ("B", 1)):
            st["closed"] = "withheld"
        elif peer == "A":
            st["confirm"] = dict(st["ready"], phase="confirm", confirm_ms=now)
            return st["confirm"]
        return None
