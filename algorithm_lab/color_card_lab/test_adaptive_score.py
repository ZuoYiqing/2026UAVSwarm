"""Handmade fictional team tallies only; no simulator or study input."""
from copy import deepcopy
import unittest

from adaptive_score import summarize
from study_cards import aggregate


def score(by=1, verified=2):
    return dict(local_finished=3, verified=verified, by_deadline=by, observed_by_deadline=0,
                offline_work=1, owner_changes=0, accepted=0, conflicts=0, score_faults=0, choices={})


def family():
    rows = []
    for block in range(1, 5):
        for slot in range(2):
            # Each of the two seeds recurs in each of four blocks.
            cfg = dict(seed=11 + slot, case_id="case-" + str(block))
            arms = {k: score() for k in ("A", "B", "Cplus", "memory", "gate", "wait_only", "inquiry")}
            arms["adaptive"] = score(by=2)
            rows.append(dict(index=len(rows) + 1, block=block, config=cfg, arms=arms))
    return rows


class AdaptiveScoreTests(unittest.TestCase):
    def test_stable_seed_removal_across_blocks(self):
        rows = family()
        before = deepcopy(rows)
        out = summarize(rows)
        self.assertEqual(rows, before)
        self.assertEqual(out["totals"], aggregate(rows))
        self.assertTrue(out["stable"])
        self.assertEqual(out["blocks"], [dict(block=b, n=2, by_delta=2, verified_delta=0, passed=True)
                                         for b in range(1, 5)])
        self.assertEqual(out["leave_one"], dict(
            passed=True, clusters=2, worst_by_delta=4, worst_verified_delta=0,
            details=[dict(seed=s, n=4, removed=4, by_delta=4, verified_delta=0, passed=True)
                     for s in (11, 12)]))
        self.assertEqual(out["paired"], dict(by_deadline=dict(wins=8, ties=0, losses=0),
                                              verified=dict(wins=0, ties=8, losses=0)))

    def test_one_bad_block_cannot_be_rescued_by_the_others(self):
        for bad in (score(by=0), score(by=1, verified=1), dict(score(by=2), conflicts=1),
                    dict(score(by=2), score_faults=1)):
            with self.subTest(bad=bad):
                rows = family()
                rows[0]["arms"]["adaptive"] = bad
                answer = summarize(rows)
                self.assertFalse(answer["stable"])
                self.assertFalse(answer["blocks"][0]["passed"])
                self.assertTrue(all(b["passed"] for b in answer["blocks"][1:]))

    def test_one_seed_can_mask_losses_and_true_ties(self):
        rows = family()
        for i, row in enumerate(rows):
            if row["config"]["seed"] == 11:
                row["arms"]["adaptive"] = score(by=3, verified=3)
            elif i == 1:
                row["arms"]["adaptive"] = score(by=0, verified=1)
            else:
                row["arms"]["adaptive"] = score()
        out = summarize(rows)
        self.assertTrue(all(b["passed"] for b in out["blocks"]))
        self.assertFalse(out["stable"])
        self.assertEqual(out["leave_one"]["worst_by_delta"], -1)
        self.assertEqual(out["leave_one"]["worst_verified_delta"], -1)
        self.assertEqual(out["paired"]["by_deadline"], dict(wins=4, ties=3, losses=1))
        self.assertEqual(out["paired"]["verified"], dict(wins=4, ties=3, losses=1))
        self.assertEqual(out["leave_one"]["details"][1]["by_delta"], 8)
        self.assertFalse(out["leave_one"]["details"][0]["passed"])

    def test_removal_rules_are_separate_and_strict(self):
        for by, verified in ((1, 2), (2, 2)):
            rows = family()
            for row in rows:
                if row["config"]["seed"] == 11:
                    row["arms"]["adaptive"] = score(by=3, verified=3)
                else:
                    row["arms"]["adaptive"] = score(by=by, verified=verified)
                    if by == 2:
                        row["arms"]["B"]["verified"] = 3
            out = summarize(rows)
            self.assertTrue(all(b["passed"] for b in out["blocks"]))
            self.assertFalse(out["stable"])
            self.assertEqual(out["leave_one"]["worst_by_delta"], 0 if by == 1 else 4)
            self.assertEqual(out["leave_one"]["worst_verified_delta"], 0 if by == 1 else -4)

    def test_same_seed_alone_cannot_pass(self):
        rows = family()
        for i, row in enumerate(rows):
            row["config"].update(seed=0, case_id=str(i))
        result = summarize(rows)
        self.assertEqual(result["leave_one"]["details"][0]["n"], 0)
        self.assertFalse(result["stable"])

    def test_reject_incomplete_or_repeated_pairs(self):
        with self.assertRaises(ValueError):
            summarize([])
        for edit in (
            lambda r: r.pop(),
            lambda r: r[0].update(index=True),
            lambda r: r[1].update(index=1),
            lambda r: r[1].update(index=10),
            lambda r: r[0].update(block=True),
            lambda r: r[0].update(block=5),
            lambda r: r[0].update(block=2),
            lambda r: r[1].update(config=dict(reversed(list(r[0]["config"].items())))),
            lambda r: r[1]["config"].update(seed=False),
            lambda r: r[0]["config"].update(extra=float("nan")),
            lambda r: r[0]["arms"].pop("inquiry"),
            lambda r: r[0]["arms"].update(unexpected=score()),
        ):
            rows = family()
            edit(rows)
            with self.subTest(edit=edit.__code__.co_firstlineno), self.assertRaises(ValueError):
                summarize(rows)

    def test_validate_entire_row_not_only_adaptive(self):
        for arm in family()[0]["arms"]:
            for bad in (dict(seed=12), dict(case_id="other"), dict(offline_work=-1),
                        dict(offline_work=True), dict(verified=4), dict(observed_by_deadline=3),
                        dict(by_deadline=3), dict(verified=0), dict(local_finished=1),
                        dict(choices={"available_work": -1}), dict(choices=[]), dict(accepted=1),
                        dict(conflicts=-1), dict(score_faults=0.0)):
                rows = family()
                rows[0]["arms"][arm].update(bad)
                with self.subTest(arm=arm, bad=bad), self.assertRaises(ValueError):
                    summarize(rows)

    def test_local_success_is_not_instant_ground_receipt(self):
        rows = family()
        arm = rows[0]["arms"]["adaptive"]
        arm.update(local_ms={"blue": 6000, "green": 5900, "red": 6200},
                   verified_ms={"blue": 6100, "green": 12000, "red": None})
        self.assertTrue(summarize(rows)["stable"])
        for field, unit, value in (("local_ms", "blue", 6100), ("verified_ms", "blue", 5900),
                                   ("verified_ms", "green", 6000), ("verified_ms", "green", 12100),
                                   ("verified_ms", "red", 6300)):
            changed = deepcopy(rows)
            changed[0]["arms"]["adaptive"][field][unit] = value
            with self.subTest(field=field, unit=unit, value=value), self.assertRaises(ValueError):
                summarize(changed)


if __name__ == "__main__":
    unittest.main()
