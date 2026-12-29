"""Policy-level checks for the learned offline card lookup."""
from copy import deepcopy
from itertools import product
from pathlib import Path
import json
import os
import unittest

from decision import decide
from experience import FrozenPolicy, context, fit
from study_cards import shared_start, spec, release_probe


def visible(**changes):
    return dict({"node": "A", "unit_id": "blue", "owner_epoch": 1, "completed": 3,
                 "total": 12, "local_ready": True, "offline_budget": 12,
                 "connected": False, "policy": "bounded_local"}, **changes)


def score(due=0, cost=0, verified=1):
    return dict(verified=verified, by_deadline=due, known_by_six=0,
                local_finished=1, negative_offline_cost=-cost)


def rows(winner):
    items = []
    for i in range(3):
        outcomes = {action: score(int(action == winner), int(action == "work"))
                    for action in ("wait", "work", "release")}
        items.append(dict(unit="blue", pair=i, context=context(visible()), outcomes=outcomes))
    return items


class ExperienceTests(unittest.TestCase):
    def test_identical_input_distinct_history_is_causal_in_algorithm(self):
        for winner in ("wait", "work", "release"):
            sample = rows(winner)
            fixed = FrozenPolicy(fit(sample))
            sample.clear()
            self.assertEqual(fixed(visible()), winner)

    def test_cold_and_unsupported_context_preserve_budget(self):
        for n in range(3):
            self.assertEqual(FrozenPolicy(fit(rows("release")[:n]))(visible()), "wait")
        self.assertEqual(FrozenPolicy(fit(rows("work")))(visible(completed=10)), "wait")

    def test_cost_only_never_justifies_release(self):
        sample = rows("work")
        for row in sample:
            row["outcomes"]["release"] = score(1)
        self.assertEqual(FrozenPolicy(fit(sample))(visible()), "work")

    def test_no_future_epoch_or_override(self):
        for winner, ready, connected, credit in product(
                ("wait", "work", "release"), (True, False), (True, False), (0, 2, 12)):
            policy = FrozenPolicy(fit(rows(winner)))
            v = visible(local_ready=ready, connected=connected, offline_budget=credit)
            original = deepcopy(v)
            actual = policy(v)
            if not ready or connected or not credit:
                self.assertEqual(actual, decide(v))
            self.assertEqual(original, v)
            with self.assertRaises(ValueError):
                policy(dict(v, peer_ready=True))
        self.assertEqual(policy(visible(owner_epoch=2, node="B", offline_budget=0)), "wait")
        self.assertEqual(policy(visible(policy="pause_on_loss")), "wait")
        self.assertEqual(release_probe(visible(node="C", unit_id="red")), "work")

    def test_reject_duplicate_training_or_invalid_release(self):
        data = rows("release")
        with self.assertRaises(ValueError):
            fit(data + data)
        state = fit(data)
        state["groups"]["ordinary/covered/far"] = state["groups"].pop(context(visible()))
        with self.assertRaises(ValueError):
            FrozenPolicy(state)

    def test_no_comparison_once_local_observations_diverge(self):
        def history(action, flag, time=800):
            view = visible(connected=flag, policy="pause_on_loss" if action=="wait" else "bounded_local")
            return {"units":{"blue":{"decisions":[dict(view=view, at_ms=time, decision=action)]}}}
        a = history("wait", False)
        self.assertTrue(shared_start(a, history("work", False), "blue"))
        self.assertIsNone(shared_start(a, history("work", True), "blue"))
        self.assertIsNone(shared_start(a, history("work", False, 1200), "blue"))

    def test_blind_conditions_unique(self):
        self.assertEqual(len(spec()["test"]), 72)
        self.assertTrue(all(r["seed"] > 26 for r in spec()["test"]))

    @unittest.skipUnless(os.environ.get("COLOR_CARD_STUDY"), "requires a completed run")
    def test_stored_candidate_decisions_replay_from_local_views(self):
        root = Path(os.environ["COLOR_CARD_STUDY"])
        data = json.loads((root / "learn/training.json").read_bytes())
        model = FrozenPolicy(data["tables"]["72"])
        for group in ("unseen", "historical"):
            reports = list((root / group).glob("*-C72.json"))
            self.assertEqual(len(reports), 72)
            for path in reports:
                report = json.loads(path.read_bytes())
                self.assertEqual(report["manifest"]["algorithm_sha256"], model.algorithm_sha256)
                self.assertFalse(report["execution_authorized"])
                for unit in report["units"].values():
                    for step in unit["decisions"]:
                        self.assertEqual(model(step["view"]), step["decision"])
