"""One-shot paper-receipt precheck for the isolated card lab; no ownership powers."""
from copy import deepcopy

from card_memory import CardMemory
from confirm_design import TTL, FRESH
from decision import decide
from episode import EpisodePolicy
from experience import digest

ROUTES = {"offer": ("A", "G"), "ask": ("G", "B"), "ready": ("B", "G"), "confirm": ("G", "A")}
IDENTITY = ("key", "green_key", "epoch", "owner", "peer", "offer_id", "opened_ms", "completed")


def same(a, b):
    return bool(a and b and all(a[k] == b[k] for k in IDENTITY))


def identifier(m):
    return digest([m["key"], m["green_key"], 1, "A", "B", m["opened_ms"], m["completed"]])


def valid(m, now, src, dst, keys):
    if not isinstance(m, dict) or m.keys() != set(IDENTITY) | {"kind", "phase", "sent_ms", "ready_ms"}:
        return False
    if (m["kind"] != "card_note" or type(m["phase"]) is not str or ROUTES.get(m["phase"]) != (src, dst)
            or any(type(m[k]) is not int for k in ("epoch", "opened_ms", "completed", "sent_ms"))
            or m["epoch"] != 1 or (m["owner"], m["peer"]) != ("A", "B")
            or (m["key"], m["green_key"]) != keys or not 0 <= m["completed"] < 9
            or not 0 < m["opened_ms"] <= m["sent_ms"] < now <= m["opened_ms"] + TTL
            or m["offer_id"] != identifier(m)):
        return False
    if m["phase"] in ("ready", "confirm"):
        stamp = m["ready_ms"]
        return (type(stamp) is int and m["opened_ms"] < stamp <= m["sent_ms"]
                and now <= stamp + FRESH and (stamp == m["sent_ms"]) == (m["phase"] == "ready"))
    return m["ready_ms"] is None and (m["opened_ms"] == m["sent_ms"]) == (m["phase"] == "offer")

class Precheck:
    """A, B and G have separate inboxes. Only actual delivery populates an inbox."""
    def __init__(self, mode, table, background):
        if mode not in ("gate", "traffic", "combined"):
            raise ValueError("invalid_precheck_mode")
        self.policy_name = mode
        self.trigger = CardMemory("memory", table)
        self.background = EpisodePolicy(background) if mode == "combined" else None
        self.algorithm_sha256 = digest(["sort-precheck-v3", mode, table,
                                       background if self.background else None, TTL, FRESH])
        self.keys = None
        self.clock = -1
        self.pending = []
        self.sent, self.events = [], []
        self.received = set()
        self.a_offer = self.a_confirm = self.b_ask = None
        self.g_offer = self.g_ready = None
        self.closed = False

    def bind(self, blue, green):
        if self.keys is not None or not blue or not green or blue == green:
            raise ValueError("new_rehearsal_required")
        self.keys = (blue, green)

    def tick(self, now, link):
        if now <= self.clock or self.pending:
            raise ValueError("bad_note_clock")
        self.clock, self.link = now, link

    def event(self, name):
        self.events.append(dict(at_ms=self.clock, reason=name))

    def queue(self, phase, parent):
        if self.clock < 12000:
            self.pending.append(dict(parent, phase=phase, sent_ms=self.clock,
                                     ready_ms=self.clock if phase == "ready" else parent["ready_ms"]))

    def finish(self, now):
        for m in self.pending:
            src, dst = ROUTES[m["phase"]]
            idx = self.link.send(now, src, dst, m)
            self.sent.append(dict(index=idx, message=deepcopy(m)))
        self.pending.clear()

    def deliver(self, now, src, dst, m):
        if now != self.clock or not valid(m, now, src, dst, self.keys):
            self.event("invalid_or_expired")
            return
        m = deepcopy(m)
        phase = m["phase"]
        if phase in self.received:
            self.event("duplicate")
            return
        if phase == "offer":
            self.g_offer = m
            self.queue("ask", m)
        elif phase == "ask":
            self.b_ask = m
        elif phase == "ready" and same(self.g_offer, m):
            self.g_ready = m
        elif phase == "confirm" and not self.closed and same(self.a_offer, m):
            self.a_confirm = m
        else:
            self.event("inactive_or_wrong_offer")
            return
        self.received.add(phase)

    def desk(self, now, worker):
        # Only B's own green desk can express readiness. No grant and no ACK here.
        if self.b_ask and now > self.b_ask["opened_ms"] + TTL:
            self.event("desk_expired")
            self.b_ask = None
        if (self.b_ask and worker["key"] == self.b_ask["green_key"]
                and worker["finished"] and worker["fresh"]):
            self.queue("ready", self.b_ask)
            self.b_ask = None

    def review(self, now, blue, green):
        m, self.g_ready = self.g_ready, None
        if m is None:
            return
        if (blue["key"] == m["key"] and blue["node"] == "A" and blue["owner_epoch"] == 1
                and blue["status"] not in ("conflict", "reported_terminal")
                and blue["terminal_sealed_ms"] is None and green["key"] == m["green_key"]
                and green["status"] == "reported_terminal" and green["node"] == "B"
                and green["owner_epoch"] == 1
                and green["terminal_sealed_ms"] is not None and green["terminal_sealed_ms"] <= now):
            self.queue("confirm", m)
        else:
            self.event("ground_withheld")

    def proof(self):
        return dict(key=self.keys[0], green_key=self.keys[1], mode=self.policy_name,
                    sent=self.sent, events=self.events)

    def end(self, reason, decision):
        self.closed = True
        self.event(reason)
        return decision

    def __call__(self, v):
        base = decide(v)
        if (v["unit_id"], v["node"], v["owner_epoch"]) != ("blue", "A", 1):
            return self.background(v) if self.background else base
        if self.closed:
            return base
        if not self.a_offer:
            if self.trigger(v) != "release" or not v["local_ready"]:
                return base
            if not 0 < self.clock < 12000 or not self.keys:
                return base
            offer = dict(kind="card_note", key=self.keys[0], green_key=self.keys[1],
                         owner="A", peer="B", epoch=1, opened_ms=self.clock,
                         completed=v["completed"], ready_ms=None)
            offer["offer_id"] = identifier(offer)
            self.a_offer = offer
            self.queue("offer", offer)
        if not v["local_ready"]:
            return self.end("mandatory", base)
        left = v["total"] - v["completed"]
        if (base != "work" or v["connected"] or v["completed"] < self.a_offer["completed"]
                or left <= 3 or v["offline_budget"] >= left):
            return self.end("withdrawn", base)
        if self.a_confirm:
            m = self.a_confirm
            if not valid(m, self.clock, "G", "A", self.keys) or not same(self.a_offer, m):
                return self.end("expired_before_choice", base)
            if self.policy_name == "traffic":
                return self.end("traffic_only", base)
            return self.end("accepted_precheck", "release")
        if self.clock >= self.a_offer["opened_ms"] + TTL:
            return self.end("timed_out", base)
        if v["offline_budget"] == 1:
            self.event("reserve_last")
            return "wait"
        return base
