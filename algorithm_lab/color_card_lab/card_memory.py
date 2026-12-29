"""A local, one-intervention memory for synthetic sorting only. Never sees the run."""
from collections import defaultdict
from copy import deepcopy

from decision import decide
from experience import digest
from memory_design import ELIGIBLE

SUPPORT = 4
LABELS = ("work", "wait", "release")
OUTCOME = ("verified", "by_deadline", "observed_by_deadline", "negative_offline_work")


def fit(rows):
    """One matched team comparison per eligible run, never count every clock tick."""
    groups, seen = defaultdict(list), set()
    for row in rows:
        if row["index"] in seen:
            raise ValueError("duplicate_experience")
        seen.add(row["index"])
        groups[row["key"]].append(row["arms"])
    table = {}
    for key, entries in sorted(groups.items()):
        scores = {a: [sum(e[a][m] for e in entries) for m in OUTCOME] for a in LABELS}
        choice = base = "work"
        if len(entries) >= SUPPORT:
            if scores["wait"] > scores["work"]:
                base = "wait"
            choice = "release" if scores["release"][:2] > scores[base][:2] else base
        table[key] = dict(support=len(entries), scores=scores, choice=choice, no_release=base)
    return table


class CardMemory:
    """Per rehearsal. Only a first blue holder may intervene; everyone else uses B.

    A gap in the expected local sequence or a cold restart mid-unit disables
    the experiment for that unit. This object never owns or refills the budget.
    """
    def __init__(self, mode, table=None, *, probe=None):
        if mode not in ("early", "memory_no", "memory"):
            raise ValueError("bad_memory_mode")
        if probe is not None and (probe not in LABELS or table is not None or mode == "memory_no"):
            raise ValueError("invalid_probe")
        self.policy_name = mode if probe is None else mode + "_probe_" + probe
        self.table = deepcopy(table or {})
        self.mode, self._probe = mode, probe
        self.algorithm_sha256 = digest(["v2", self.policy_name, self.table])
        self._seen, self._streak, self._recovered = 0, 0, False
        self._next = None
        self._stop = False
        self.record = None

    def __call__(self, view):
        baseline = decide(view)
        if (view["unit_id"], view["node"], view["owner_epoch"]) != ELIGIBLE or self._stop:
            return baseline
        now = (view["total"], view["completed"], view["offline_budget"])
        if (view["policy"] != "bounded_local" or not view["local_ready"]
                or (self._next is None and view["completed"] != 0)
                or (self._next is not None and now != self._next)):
            self._stop = True
            return baseline
        self._seen += 1
        if view["connected"]:
            self._recovered |= self._streak > 0
            self._streak = 0
        else:
            self._streak += 1
        self._next = (now[0], now[1] + int(baseline == "work"),
                      now[2] - int(not view["connected"] and baseline == "work"))
        if self._streak != (1 if self.mode == "early" else 2) or baseline != "work":
            return baseline

        left = now[0] - now[1]
        key = "/".join(("covered" if now[2] >= left else "limited",
                        "near" if left <= 3 else "far", "recovered" if self._recovered else "first"))
        data = self.table.get(key)
        choice = baseline
        if self._probe:
            choice = self._probe
        elif data and data["support"] >= SUPPORT:
            choice = data["no_release" if self.mode == "memory_no" else "choice"]
            if choice not in LABELS or self.mode == "memory_no" and choice == "release":
                raise ValueError("invalid_memory_choice")
        self._stop = True
        self.record = dict(step=self._seen, key=key, choice=choice, streak=self._streak,
                           support=data["support"] if data else 0, input_digest=digest(view))
        return choice
