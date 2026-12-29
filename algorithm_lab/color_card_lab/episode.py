"""Exploratory timing ablation: reuse the SAME table at outage onset, not each tick."""
from decision import decide
from experience import FrozenPolicy, digest


class EpisodePolicy:
    policy_name = "episode_local"

    def __init__(self, table):
        self._base = FrozenPolicy(table)
        self.algorithm_sha256 = digest(["episode-v1", self._base.algorithm_sha256])
        # Ephemeral, one map per simulated run. A key cannot inspect another key.
        self._expected = {}

    def __call__(self, view):
        envelope = decide(view)
        key = (view["node"], view["unit_id"])
        prior = self._expected.pop(key, None)
        # Never cache readiness, online status or a grant of offline budget.
        if view["connected"] or envelope != "work":
            return envelope
        now = (view["owner_epoch"], view["total"], view["completed"], view["offline_budget"])
        choice = "work" if now == prior else self._base(view)
        if choice == "work" and view["completed"] + 1 < view["total"] and view["offline_budget"] > 1:
            self._expected[key] = (view["owner_epoch"], view["total"], view["completed"] + 1,
                                   view["offline_budget"] - 1)
        return choice
