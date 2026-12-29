"""Tiny empirical policy for fictional color cards. No I/O, lookup by run or hidden state."""
from hashlib import sha256
import json

from decision import decide as baseline

VERSION = "card-experience-v1"
MIN_SUPPORT = 3
# Compare evidence first; credit local results separately. Prefer conserving
# scarce offline credits when there is no observed completion advantage.
RANK = ("verified", "by_deadline", "known_by_six", "local_finished", "negative_offline_cost")


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def context(view):
    """Only the original blue owner has a reviewed successor."""
    owner = ("blue_A" if (view["unit_id"], view["node"], view["owner_epoch"]) == ("blue", "A", 1)
             else "ordinary")
    left = view["total"] - view["completed"]
    credit = "covered" if view["offline_budget"] >= left else "limited"
    stage = "near" if left <= 3 else "far"
    return "/".join((owner, credit, stage))


def rank(scores):
    return tuple(sum(row[k] for row in scores) for k in RANK)


def fit(rows):
    """One comparison per unit/pair at most. No inference on unobserved actions."""
    groups, seen = {}, set()
    for row in rows:
        identity = (row["pair"], row["unit"])
        if identity in seen:
            raise ValueError("duplicate_training_unit")
        seen.add(identity)
        groups.setdefault(row["context"], []).append(row["outcomes"])
    result = {}
    for key, samples in sorted(groups.items()):
        scores = {action: rank([s[action] for s in samples]) for action in ("wait", "work", "release")
                  if all(action in s for s in samples)}
        if len(samples) < MIN_SUPPORT:
            winner = "wait"
        else:
            # Stable tie break: wait before work. Irreversible release requires
            # strictly better verified count or verified-on-time count.
            winner = "work" if scores["work"] > scores["wait"] else "wait"
            if ("release" in scores and key.startswith("blue_A/")
                    and scores["release"][:2] > scores[winner][:2]):
                winner = "release"
        result[key] = dict(action=winner, support=len(samples), scores=scores)
    return {"version": VERSION, "rank": list(RANK), "min_support": MIN_SUPPORT, "groups": result}


class FrozenPolicy:
    """Drop-in callback for the offline bounded_local envelope only."""
    policy_name = "learned_local"

    def __init__(self, table):
        if (table["version"] != VERSION or table["rank"] != list(RANK)
                or table["min_support"] != MIN_SUPPORT):
            raise ValueError("wrong_policy_format")
        self._choices = {}
        for key, row in table["groups"].items():
            action = row["action"]
            if action not in ("work", "release", "wait") or (
                    action == "release" and not key.startswith("blue_A/")):
                raise ValueError("unsupported_choice")
            if action != "wait" and row["support"] < MIN_SUPPORT:
                raise ValueError("insufficient_evidence")
            self._choices[key] = action
        self.algorithm_sha256 = digest(table)

    def explain(self, view):
        default = baseline(view)  # validates exact fields/types, rejects unknown policy
        if not view["local_ready"]:
            return "release", "LOCAL_NOT_READY"
        if view["connected"]:
            return "work", "CONNECTED_READY"
        if default == "wait":
            return "wait", "OFFLINE_PAUSED_OR_EMPTY"
        key = context(view)
        if key not in self._choices:
            return "wait", "UNSEEN_CONTEXT"
        return self._choices[key], key

    def __call__(self, view):
        return self.explain(view)[0]
