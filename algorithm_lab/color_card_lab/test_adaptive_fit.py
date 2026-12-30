"""Small invented scorecards only. No replay, trial or fitting artifacts."""
from copy import deepcopy
import json
import unittest

from adaptive_fit import fit

KEY = "blue/short/far"


def score(verified=2, due=1, seen=1, waited=0, notes=0):
    return dict(verified=verified, by_deadline=due, observed_by_deadline=seen,
                waited=waited, note_count=notes)


def rows(key=KEY, seeds=(1, 1, 2, 2), **changes):
    items = []
    for i, seed in enumerate(seeds, 1):
        arms = {"work": score(), **{f"wait{j}": score() for j in range(1, 5)}}
        if key == KEY:
            arms.update({f"offer{j}": score() for j in range(1, 5)})
        arms.update(deepcopy(changes))
        items.append(dict(index=i, seed=seed, unit=key.split("/")[0], key=key, arms=arms))
    return items


class AdaptiveFitTests(unittest.TestCase):
    def test_support_distinct_seeds_and_missing_action(self):
        self.assertEqual(fit([]), {})
        data = rows(wait1=score(2, 2), offer2=score(3, 2))
        self.assertEqual(fit(data[:3])[KEY]["reason_code"], "insufficient_support")
        del data[-1]["arms"]["offer2"]
        table = fit(data)[KEY]
        self.assertEqual(table["choice"], "wait1")
        self.assertEqual(table["support"], 4)
        self.assertEqual(table["scores"]["offer2"]["support"], 3)
        self.assertEqual(table["scores"]["offer2"]["reason_code"], "incomplete_pairs")
        self.assertIsNone(table["scores"]["offer2"]["rank"])
        data = rows(seeds=(9, 9, 9, 9), wait1=score(3, 3))
        table = fit(data)[KEY]
        self.assertEqual(table["choice"], "work")
        self.assertEqual(table["scores"]["wait1"]["reason_code"], "insufficient_improving_seeds")

    def test_gain_is_counted_per_seed_and_both_primary_counts_are_protected(self):
        data = rows(wait1=score(3, 2))
        data[-1]["arms"]["wait1"] = score(1, 0, 0)
        table = fit(data)[KEY]
        self.assertEqual(table["choice"], "work")
        self.assertEqual(table["scores"]["wait1"]["improved_seeds"], [1])
        self.assertEqual(table["scores"]["wait1"]["seed_deltas"][1],
                         dict(seed=2, verified=0, by_deadline=0))
        # Seed 2 is up in final count but down in timeliness: not a winning seed.
        data[-2]["arms"]["wait1"] = score(3, 0, 0)
        data[-1]["arms"]["wait1"] = score(3, 1)
        self.assertEqual(fit(data)[KEY]["scores"]["wait1"]["improved_seeds"], [1])
        # Gains on different metrics in two groups qualify together.
        data = rows(wait1=score(3, 1))
        for row in data[-2:]:
            row["arms"]["wait1"] = score(2, 2)
        selected = fit(data)[KEY]
        self.assertEqual(selected["choice"], "wait1")
        self.assertEqual(selected["scores"]["wait1"]["improved_seeds"], [1, 2])
        self.assertEqual(selected["scores"]["wait1"]["totals"], score(10, 6, 4))

    def test_total_regression_or_exact_tie_cannot_be_rescued_by_seed_wins(self):
        data = rows(seeds=(1, 2, 3, 3), wait1=score(3, 1), wait2=score(2, 2),
                    wait3=score(2, 2), work=score(waited=4))
        for row in data[-2:]:
            row["arms"]["wait1"] = score(2, 0, 0)
            row["arms"]["wait2"] = score(1, 1)
            row["arms"]["wait3"] = score(2, 0, 0)
        table = fit(data)[KEY]
        self.assertEqual(table["choice"], "work")
        scores = table["scores"]
        for name in ("wait1", "wait2"):
            self.assertEqual(scores[name]["reason_code"], "primary_regression")
        self.assertEqual(scores["wait3"]["reason_code"], "no_primary_gain")

    def test_tie_break_chain_and_declaration_order(self):
        for a, first, b, second in [
            ("offer4", score(3, 1), "wait1", score(2, 2)),
            ("offer4", score(3, 3, 0), "wait1", score(3, 2, 2)),
            ("offer4", score(3, 2, 2, 4), "wait1", score(3, 2, 1, 1)),
            ("offer4", score(3, 2, 1, 0, 4), "wait1", score(3, 2, 1, 1, 0)),
            ("wait4", score(3, 2, 1, 1, 0), "offer1", score(3, 2, 1, 1, 1)),
            ("offer1", score(3, 2), "wait2", score(3, 2)),
            ("wait2", score(3, 2), "offer2", score(3, 2)),
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(fit(rows(**{b: second, a: first}))[KEY]["choice"], a)

    def test_same_case_three_desks_is_legal_and_results_are_reproducible(self):
        data = rows(wait1=score(3)) + rows("red/short/near") + rows("green/covered/far")
        original = deepcopy(data)
        table = fit(data)
        self.assertEqual(data, original)
        self.assertEqual(table, fit(list(reversed(data))))
        self.assertEqual(table, json.loads(json.dumps(table)))
        self.assertEqual(table[KEY]["choice"], "wait1")
        self.assertEqual(table["red/short/near"]["choice"], "work")
        self.assertNotIn("offer1", table["green/covered/far"]["scores"])

    def test_invalid_identity_cross_bucket_reuse_and_bad_counts(self):
        single = rows()[0]
        for invalid in [dict(single, seed=True), dict(single, key="red/short/far"),
                        dict(single, arms={}), dict(single, arms=dict(work=score(due=3))),
                        dict(single, arms=dict(work=score(waited=True))),
                        dict(single, arms=dict(work=score(notes=-1))),
                        rows("green/short/far", offer1=score(3))[0],
                        rows("blue/covered/far", offer2=score(3))[0],
                        rows("blue/short/near", offer3=score(3))[0]]:
            with self.assertRaises(ValueError):
                fit([invalid])
        with self.assertRaisesRegex(ValueError, "duplicate_desk_intervention"):
            fit([single, rows("blue/covered/near")[0]])
        with self.assertRaisesRegex(ValueError, "inconsistent_case_seed"):
            fit([single, rows("red/covered/near", seeds=(2,))[0]])


if __name__ == "__main__":
    unittest.main()
