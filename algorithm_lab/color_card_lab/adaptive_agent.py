"""Local episode selector for the fictional desks. No external inputs or persistent permissions."""
from copy import deepcopy

from adaptive_design import ACTIONS
from confirm_agent import Precheck
from decision import decide
from experience import digest


def bucket(view):
    left = view["total"] - view["completed"]
    return "/".join((view["unit_id"], "short" if view["offline_budget"] < left else "covered",
                     "near" if left <= 3 else "far"))


def options(key):
    return ACTIONS if key == "blue/short/far" else ACTIONS[:5]


class Selector:
    """One object per rehearsal. The desks have separate state, never another desk's inputs."""
    def __init__(self, table, prior, mode="adaptive", probe=None):
        if mode not in ("adaptive", "inquiry", "wait_only") or (probe and (table or mode != "adaptive")):
            raise ValueError("bad_selector_mode")
        self.table, self.probe = deepcopy(table), probe
        self.mode = mode
        self.policy_name = mode if not probe else "trial_" + "_".join(probe)
        self.algorithm_sha256 = digest(["adaptive-sort-v4", mode, probe, table, prior])
        self.gate = Precheck("gate" if mode == "adaptive" else "traffic", prior, None)
        self.slots = {}
        self.expected = {}
        self.stopped = set()

    def bind(self, blue, green):
        self.gate.bind(blue, green)

    def tick(self, now, link):
        self.gate.tick(now, link)

    def review(self, now, blue, green):
        self.gate.review(now, blue, green)

    def desk(self, now, worker):
        self.gate.desk(now, worker)

    def deliver(self, now, src, dst, msg):
        self.gate.deliver(now, src, dst, msg)

    def finish(self, now):
        if self.mode == "wait_only":
            self.gate.pending.clear()  # reserve locally for the same cap; no messages
        self.gate.finish(now)

    def select(self, view):
        key, unit = bucket(view), view["unit_id"]
        row = self.table.get(key, {})
        support = row.get("support", 0)
        choice = row["choice"] if support >= 4 else "work"
        if self.probe and self.probe[0] == unit:
            choice = self.probe[1]
        if choice not in options(key):
            raise ValueError("choice_not_available")
        return dict(unit=unit, key=key, choice=choice, support=support,
                    at_ms=self.gate.clock, input_sha256=digest(view), waited=0,
                    cap=0 if choice == "work" else int(choice[-1]), status="selected")

    def __call__(self, v):
        default = decide(v)
        unit = v["unit_id"]
        if (v["owner_epoch"] != 1 or v["policy"] != "bounded_local" or unit in self.stopped
                or (unit, v["node"]) not in (("blue", "A"), ("green", "B"), ("red", "C"))):
            return default
        now = (v["total"], v["completed"], v["offline_budget"])
        if (unit not in self.expected and now[1] != 0) or self.expected.get(unit, now) != now:
            self.stopped.add(unit)
            return default
        result = self._choose(v, default)
        self.expected[unit] = (now[0], now[1] + int(result == "work"),
                               now[2] - int(not v["connected"] and result == "work"))
        return result

    def _choose(self, v, default):
        unit = v["unit_id"]
        slot = self.slots.get(unit)
        if not v["local_ready"]:
            if slot:
                slot["status"] = "mandatory"
            self.stopped.add(unit)
            if unit == "blue":
                self.gate.closed = True
            return default
        if slot is None:
            if v["connected"] or default != "work":
                if unit == "blue":
                    self.gate(v)  # only prime V3's local progress check
                return default
            slot = self.slots[unit] = self.select(v)
        choice = slot["choice"]
        if choice == "work" or choice.startswith("wait"):
            if v["connected"] or default != "work" or slot["waited"] >= slot["cap"]:
                self.stopped.add(unit)
                slot["status"] = "recovered" if v["connected"] else "continue"
                return default
            slot["waited"] += 1
            return "wait"

        # A deferred offer works on the first missed tick. The unchanged V3 trigger
        # must independently qualify the next tick before sending a single note.
        if self.gate.clock != slot["at_ms"] and self.gate.a_offer is None:
            if (v["connected"] or self.gate.clock - slot["at_ms"] != 400
                    or v["total"] - v["completed"] <= 3 or default != "work"):
                self.stopped.add(unit)
                slot["status"] = "no_longer_eligible"
                return default
        # A confirmation present exactly at the cap still has to pass V3's checks.
        if (self.gate.a_offer and not self.gate.a_confirm and not v["connected"]
                and slot["waited"] >= slot["cap"]):
            result = self.gate.end("local_wait_limit", default)
        else:
            result = self.gate(v)
            if result == "wait" and default == "work":
                slot["waited"] += 1
        if self.gate.closed:
            slot["status"] = self.gate.events[-1]["reason"]
            self.stopped.add(unit)
        return result

    def evidence(self):
        return [dict(row) for row in self.slots.values()]
