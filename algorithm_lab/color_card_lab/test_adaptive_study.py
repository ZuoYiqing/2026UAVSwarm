"""Extra paired prefix and evidence checks; no outcome-based tuning."""
import os
from pathlib import Path
import unittest

from adaptive_agent import bucket
from adaptive_train import common, design, experiment, policy, study
from adaptive_eval import score
from harness import Harness
from memory_fit import HERE
from study_cards import read


class Protocol(unittest.TestCase):
    def test_disjoint_loss_seeds_and_windows(self):
        d = design()
        past = d["development"]
        new = [r["config"] for group in d["families"].values() for r in group]
        self.assertEqual((len(past), len(new)), (540,408))
        self.assertFalse({r["seed"] for r in past} & {r["seed"] for r in new})
        def times(c):
            return tuple(tuple(s[1:]) for s in c["slips"] if s[0] == "A")
        windows = {times(c) for c in new if "slips" in c}
        self.assertEqual(len(windows), 16)
        self.assertFalse(windows & {times(c) for c in past if "slips" in c})
        for name, count in [("native",6), ("extended",4)]:
            blocks = [{r["config"]["seed"] for r in d["families"][name] if r["block"] == block}
                      for block in range(1,5)]
            self.assertTrue(all(len(s) == count for s in blocks))
            self.assertEqual(len(set.union(*blocks)), count*4)

    def test_role_remains_local(self):
        self.assertEqual(bucket(dict(unit_id="green", offline_budget=3, total=6, completed=3)),
                         "green/covered/near")
        self.assertEqual(bucket(dict(unit_id="blue", offline_budget=1, total=12, completed=8)),
                         "blue/short/far")


@unittest.skipUnless(os.getenv("COLOR_CARD_RUNTIME"), "requires the pinned lab")
class SmallExamples(unittest.TestCase):
    def setUp(self):
        self.h = Harness(Path(os.environ["COLOR_CARD_RUNTIME"]))
        self.table = read(HERE/"memory_v2.json")["tables"]["memory"]
        self.cfg = dict(profile="limited", case_id="budget", seed=17, load="quiet",
                        cut="A", slips=[["A", 1100, 12000]])

    def test_single_intervention_and_offer_horizon(self):
        rows = list(study(self.h, self.cfg, 1, self.table))
        self.assertEqual(len(rows), 1)
        a = rows[0]["arms"]
        self.assertEqual(len(a), 9)
        self.assertEqual(a["work"]["verified"], 2)
        self.assertEqual(a["offer1"]["waited"], 1)
        self.assertEqual(a["offer2"]["waited"], 2)
        self.assertEqual(a["offer2"]["verified"], 3)
        self.assertEqual(a["offer4"]["waited"], 2)

    def test_prior_same_tick_actions_but_no_future_work_in_prefix(self):
        trial = experiment(self.h, self.cfg, {}, self.table)
        reference = common(trial, "green", 400)
        trial["units"]["red"]["events"][1]["completed"] += 1
        self.assertEqual(common(trial, "green", 400), reference)
        trial["units"]["blue"]["decisions"][0]["decision"] = "wait"
        self.assertNotEqual(common(trial, "green", 400), reference)

    def test_policy_audit_distinguishes_no_note_no_adoption_and_release(self):
        table = {"blue/short/far": {"choice": "offer2", "support": 4}}
        for mode in ("wait_only", "inquiry", "adaptive"):
            trial = experiment(self.h, self.cfg, table, self.table, mode)
            result = score(self.h, trial, mode, self.cfg, table)
            self.assertEqual(result["note_count"], 0 if mode == "wait_only" else 4)
            self.assertEqual(result["consumed"], mode == "adaptive")
            trial["selector"][0]["waited"] += 1
            with self.assertRaises(ValueError):
                score(self.h, trial, mode, self.cfg, table)


@unittest.skipUnless(os.getenv("CARD_ADAPTIVE"), "requires complete adaptive archive")
class FrozenStudy(unittest.TestCase):
    def test_export_is_minimal_and_matches_frozen_training(self):
        root = Path(os.environ["CARD_ADAPTIVE"])
        frozen = read(root/"evaluation_lock.json")["training_sha256"]
        learned = policy(root, frozen)
        self.assertTrue(learned)
        compact = read(HERE/"adaptive_v4.json")
        self.assertEqual(compact["policy"], learned)
        self.assertEqual(compact["training_sha256"], frozen)
        self.assertEqual(compact["evidence_sha256"], read(root/"selection.json")["evidence"])
        for entry in learned.values():
            self.assertEqual(set(entry), {"choice","support"})
        with self.assertRaisesRegex(ValueError, "wrong_frozen"):
            policy(root, "0" * 64)
