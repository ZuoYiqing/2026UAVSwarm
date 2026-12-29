"""Retrospective timing check, without advancing the communication simulator."""
from pathlib import Path
import json
import os
import unittest

from episode import EpisodePolicy
from experience import FrozenPolicy


TABLE = json.loads(Path(__file__).with_name("policy_v1.json").read_bytes())


def blue(completed=8, offline_budget=10, **changes):
    return dict(dict(node="A", unit_id="blue", owner_epoch=1, total=12, completed=completed,
                     local_ready=True, offline_budget=offline_budget, connected=False,
                     policy="bounded_local"), **changes)


class EpisodeTests(unittest.TestCase):
    def test_first_action_not_indefinite_permission(self):
        episode = EpisodePolicy(TABLE)
        original = FrozenPolicy(TABLE)
        self.assertEqual(episode(blue()), "work")
        self.assertEqual(original(blue(9, 9)), "wait")
        self.assertEqual(episode(blue(9, 9)), "work")
        self.assertEqual(episode(blue(10, 8, local_ready=False)), "release")
        self.assertEqual(episode(blue(11, 0)), "wait")

    def test_new_ownership_cannot_inherit_intention(self):
        for next_step in (blue(9, 9, owner_epoch=2), blue(9, 9, connected=True),
                          blue(9, 9, policy="pause_on_loss"), blue(9, 9, node="B")):
            ep = EpisodePolicy(TABLE)
            self.assertEqual(ep(blue()), "work")
            self.assertEqual(ep(next_step), FrozenPolicy(TABLE)(next_step))
        fresh = EpisodePolicy(TABLE)
        fresh(blue())
        fresh(blue(9, 9, connected=True))
        self.assertEqual(fresh(blue(10, 9)), "wait")

    def test_reset_or_mismatched_progress_falls_back_to_table(self):
        for v in (blue(9, 10), blue(10, 9), blue(9, 0)):
            ep = EpisodePolicy(TABLE)
            ep(blue())
            self.assertEqual(ep(v), "wait")
        self.assertEqual(EpisodePolicy(TABLE)(blue(9, 9)), "wait")

    @unittest.skipUnless(os.environ.get("COLOR_CARD_STUDY"), "requires the full experiment")
    def test_published_table_is_exactly_the_one_used(self):
        root = Path(os.environ["COLOR_CARD_STUDY"])
        self.assertEqual(TABLE, json.loads((root / "learn/training.json").read_bytes())["tables"]["72"])
        for group in ("historical", "unseen"):
            for i in range(1,73):
                path = root / "episode" / f"{group}-{i:02}.json"
                report = json.loads(path.read_bytes())
                # The callback retains only each unit's immediately previous intent.
                ep = EpisodePolicy(TABLE)
                self.assertEqual(ep.algorithm_sha256, report["manifest"]["algorithm_sha256"])
                for unit in report["units"].values():
                    for step in unit["decisions"]:
                        self.assertEqual(ep(step["view"]), step["decision"])
