"""Seed-17 fixtures only. No selection or scoring on the study's held-out runs."""
from copy import deepcopy
import os
from pathlib import Path
import unittest

from decision import decide
from harness import Harness
from slips import run_case
from study_cards import measure


BASE = dict(profile="clean", case_id="handoff", policy="bounded_local",
            cut="A", load="quiet", seed=17)


@unittest.skipUnless(os.environ.get("COLOR_CARD_RUNTIME"), "Needs pinned Runtime research sources")
class SlipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = Harness(Path(os.environ["COLOR_CARD_RUNTIME"]))

    def test_empty_is_exact_baseline_and_input_unchanged(self):
        for choose in (None, decide):
            expected = self.h.run(BASE, choose)
            self.assertEqual(run_case(self.h, BASE, choose), expected)
            self.assertEqual(run_case(self.h, dict(BASE, slips=[]), choose), expected)
            cfg = dict(BASE, slips=[["A", 100, 500]])
            original = deepcopy(cfg)
            trial = run_case(self.h, cfg, choose)
            self.assertEqual(cfg, original)
            self.assertNotEqual(trial["schema"], expected["schema"])
            self.assertNotEqual(trial["manifest"]["run_id"], expected["manifest"]["run_id"])
            self.assertEqual(trial["manifest"]["slips"], cfg["slips"])
            self.assertEqual(run_case(self.h, cfg, choose), trial)
            self.assertFalse(trial["live"] or trial["execution_authorized"])

    def test_receive_clock_half_open_and_overlapping_windows(self):
        trial = run_case(self.h, dict(BASE, slips=[["A", 100, 500], ["A", 250, 499]]))
        tr = trial["transport"]
        self.assertEqual(tr["slipped_ack_count"], 2)
        self.assertEqual([r["received_ms"] for r in tr["slipped_acks"]], [100, 300])
        self.assertEqual([r["sent_ms"] for r in tr["slipped_acks"]], [0, 200])
        for r in tr["slipped_acks"]:
            self.assertEqual((r["src"], r["dst"], r["kind"]), ("G", "A", "ack"))
            self.assertTrue(any(p["sha256"] == r["sha256"] and r["received_ms"] in p["seen_ms"]
                                for p in tr["log"]))
        self.assertEqual(tr["stats"]["dropped"], 0)
        self.assertEqual(sum(len(p["seen_ms"]) for p in tr["log"]), tr["stats"]["delivered"])
        self.assertEqual(measure(self.h, trial)["verified"], 3)

    def test_grants_survive_and_takeover_does_not_get_budget(self):
        trial = run_case(self.h, dict(BASE, slips=[["B", 2500, 12100]]), decide)
        self.assertEqual(measure(self.h, trial)["accepted"], 1)
        blue = trial["units"]["blue"]
        self.assertEqual(len(blue["grants"]), 1)
        successor = [r for r in blue["decisions"] if r["view"]["node"] == "B"]
        self.assertTrue(successor)
        self.assertEqual(successor[0]["decision"], "work")
        self.assertTrue(all(r["view"]["offline_budget"] == 0 for r in successor))
        offline = [r["decision"] for r in successor if not r["view"]["connected"]]
        self.assertTrue(offline and set(offline) == {"wait"})
        self.assertTrue(all(r["dst"] == "B" and r["kind"] == "ack"
                            for r in trial["transport"]["slipped_acks"]))

    def test_original_budget_and_no_schedule_in_view(self):
        cfg = dict(BASE, case_id="budget", slips=[["A", 100, 12100]])

        def callback(view):
            self.assertNotIn("slips", view)
            return decide(view)

        report = run_case(self.h, cfg, callback)
        self.assertEqual(measure(self.h, report)["offline_work"], 2)
        self.assertEqual(report["units"]["blue"]["decisions"][-1]["decision"], "wait")
        self.assertEqual(measure(self.h, run_case(self.h, dict(cfg, policy="pause_on_loss")))["offline_work"], 0)

    def test_restored_after_exception_and_invalid_intervals(self):
        original = self.h._lab.LabLink
        baseline = self.h.run(BASE)
        with self.assertRaisesRegex(ValueError, "unknown_card_choice"):
            run_case(self.h, dict(BASE, slips=[["C", 1, 2000]]), lambda view: "invalid")
        self.assertIs(self.h._lab.LabLink, original)
        self.assertEqual(self.h.run(BASE), baseline)
        for invalid in (None, ["A"], [["G", 0, 1]], [["B", -1, 1]], [["C", 1, 1]],
                        [["A", 2, 1]], [["A", False, 1]], [["A", 0, 2.0]]):
            with self.subTest(slips=invalid), self.assertRaises(ValueError):
                run_case(self.h, dict(BASE, slips=invalid))
