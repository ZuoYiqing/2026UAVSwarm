"""Independent checks of the offline color-card decision boundary."""
import unittest
from itertools import product

from decision import decide
from compare import compare


def view(**changes):
    return dict({
        "node": "A", "unit_id": "blue", "owner_epoch": 0,
        "completed": 0, "total": 3, "local_ready": True,
        "offline_budget": 1, "connected": False, "policy": "bounded_local",
    }, **changes)


class DecisionTests(unittest.TestCase):
    def test_comparison_counts_local_progress_not_ground_acceptance(self):
        runs = compare()
        self.assertEqual(runs, compare())
        pause, bounded = runs["pause_on_loss"], runs["bounded_local"]
        for rows in (pause, bounded):
            self.assertEqual(len(rows), 7)
            self.assertEqual([r["view"]["connected"] for r in rows],
                             [True, False, False, False, True, False, False])
            self.assertEqual(rows[-1]["choice"], "release")
        self.assertEqual([r["completed_after"] for r in pause], [1, 1, 1, 1, 2, 2, 2])
        self.assertEqual([r["offline_budget_after"] for r in pause], [2]*7)
        self.assertEqual([r["completed_after"] for r in bounded], [1, 2, 3, 3, 4, 4, 4])
        self.assertEqual([r["offline_budget_after"] for r in bounded], [2, 1, 0, 0, 0, 0, 0])

    def test_decision_table(self):
        # Each pair gives the expected result with zero and positive budget.
        cases = {
            # ready, connected, policy
            (False, False, "pause_on_loss"): ("release", "release"),
            (False, False, "bounded_local"): ("release", "release"),
            (False, True, "pause_on_loss"): ("release", "release"),
            (False, True, "bounded_local"): ("release", "release"),
            (True, False, "pause_on_loss"): ("wait", "wait"),
            (True, False, "bounded_local"): ("wait", "work"),
            (True, True, "pause_on_loss"): ("work", "work"),
            (True, True, "bounded_local"): ("work", "work"),
        }
        for (ready, connected, policy), outcomes in cases.items():
            for budget, expected in enumerate(outcomes):
                local = view(local_ready=ready, connected=connected,
                             policy=policy, offline_budget=budget)
                with self.subTest(local=local):
                    original = local.copy()
                    self.assertEqual(decide(local), expected)
                    self.assertEqual(local, original)

    def test_interleaved_nodes_do_not_spend_each_others_budget(self):
        frozen = view()
        for node, color in product("ABC", ("red", "green", "blue")):
            other = view(node=node, unit_id=color, owner_epoch=4, completed=2)
            with self.subTest(node=node, color=color):
                self.assertEqual(decide(frozen), "work")
                self.assertEqual(decide(other), "work")
                self.assertEqual(decide(dict(other, offline_budget=0)), "wait")
                self.assertEqual(decide(frozen), "work")
        self.assertEqual(frozen, view())

    def test_only_complete_local_views(self):
        for field in view():
            incomplete = view()
            del incomplete[field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                decide(incomplete)
        for extra in ("held", "other_nodes", "future_recovery"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                decide(view(**{extra: False}))

    def test_invalid_types_ranges_and_finished_units(self):
        invalid = {
            "node": ["G"], "unit_id": ["yellow"], "policy": ["unknown"],
            "local_ready": [1, "true"], "connected": [0, None],
            "owner_epoch": [-1, True, 1.0], "offline_budget": [-1, False, "1"],
            "completed": [-1, False, 1.0, 3, 4], "total": [0, -1, True, 3.0],
        }
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    decide(view(**{field: value}))
