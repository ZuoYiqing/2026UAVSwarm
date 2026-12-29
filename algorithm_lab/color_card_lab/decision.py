"""One local choice for an owned, unfinished unit in the offline color-card lab."""

_KEYS = frozenset({
    "node", "unit_id", "owner_epoch", "completed", "total",
    "local_ready", "offline_budget", "connected", "policy",
})


def decide(view: dict) -> str:
    """Return a suggestion, never alter progress, ownership, budget or the input."""
    if type(view) is not dict or view.keys() != _KEYS:
        raise ValueError("INVALID_CARD_VIEW")
    if view["node"] not in ("A", "B", "C") or view["unit_id"] not in ("blue", "green", "red"):
        raise ValueError("UNKNOWN_CARD_OR_NODE")
    if view["policy"] not in ("pause_on_loss", "bounded_local"):
        raise ValueError("UNKNOWN_CARD_POLICY")
    if any(type(view[k]) is not bool for k in ("local_ready", "connected")):
        raise ValueError("INVALID_CARD_FLAGS")
    if any(type(view[k]) is not int or view[k] < 0
           for k in ("owner_epoch", "completed", "total", "offline_budget")):
        raise ValueError("INVALID_CARD_COUNTERS")
    if view["completed"] >= view["total"]:
        raise ValueError("EXPECTED_UNFINISHED_CARD")

    # Releasing does not transfer ownership. The experiment records that separately.
    if not view["local_ready"]:
        return "release"
    if view["connected"]:
        return "work"
    if view["policy"] == "pause_on_loss" or view["offline_budget"] == 0:
        return "wait"
    return "work"
