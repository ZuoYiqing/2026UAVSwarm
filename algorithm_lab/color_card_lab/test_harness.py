"""Exercise only pinned in-process color-card trials. Set COLOR_CARD_RUNTIME to run."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import unittest

from decision import decide
from harness import Harness


BASE = {"profile": "lossy", "policy": "bounded_local", "case_id": "handoff", "seed": 18}

# From Runtime 1397a31 docs/fixtures/runtime_link_lab_reference_v1.json.
WITNESSES = (
    (BASE, "563c71a19b3854c2c3fa99de2aa68c7698715815c53a4309450253a1a96eed17"),
    (dict(BASE, policy="pause_on_loss"), "28f42f07edbed6a0b3c0d1a9eb5f91eba99b6af07f46fef2d8905c8b2b5798b0"),
    (dict(BASE, profile="partition", seed=17), "7957fbfe4fc02fe3db7c5a6b4d999045f2a78ae869be0ae9f8a26a5cbe884460"),
)


def digest(report):
    data = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256((data + "\n").encode()).hexdigest()


@unittest.skipUnless(os.environ.get("COLOR_CARD_RUNTIME"), "Needs pinned local Runtime research sources")
class HarnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["COLOR_CARD_RUNTIME"])
        cls.lab = Harness(cls.root)

    def test_historical_witnesses_and_counterexample(self):
        times = []
        for config, fingerprint in WITNESSES:
            report = self.lab.run(config)
            self.assertEqual(digest(report), fingerprint)
            times.append(self.lab.summarize(report)["local_ms"]["blue"])
        self.assertEqual(times, [6400, 6000, 7600])

    def test_controls_are_identical_except_research_identity(self):
        control = self.lab.run(BASE)
        trial = self.lab.run(BASE, decide)
        self.assertNotEqual(trial["schema"], control["schema"])
        for key in ("frames", "units", "transport", "summary"):
            self.assertEqual(trial[key], control[key])
        identity = trial["manifest"]
        self.assertEqual(identity["wire_run_id"], control["manifest"]["run_id"])
        self.assertNotEqual(identity["run_id"], identity["wire_run_id"])
        self.assertEqual(identity["policy"], "learned_local")
        self.assertIsNone(identity["algorithm_sha256"])
        self.assertFalse(trial["execution_authorized"])
        self.assertFalse(trial["live"])
        self.assertEqual(trial, self.lab.run(BASE, decide))

    def test_isolation_and_failed_choices(self):
        def edit(v):
            v["connected"] = False
            return "work"

        def nested(v):
            self.lab.run(BASE)

        with self.assertRaisesRegex(RuntimeError, "busy"):
            self.lab.run(BASE, nested)
        with self.assertRaisesRegex(ValueError, "bounded"):
            self.lab.run(dict(BASE, policy="pause_on_loss"), decide)
        for policy in (edit, lambda v: None, lambda v: "work", lambda v: "wait", lambda v: "release"):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.lab.run(BASE, policy)
            self.assertEqual(digest(self.lab.run(BASE)), WITNESSES[0][1])
        with self.assertRaisesRegex(ValueError, "out_of_bounds"):
            self.lab.run(dict(BASE, profile="blackout", case_id="budget"), lambda v: "work")

    def test_proactive_release_is_not_a_transfer(self):
        def release_early(v):
            if v["node"] == "A" and v["completed"] >= 3:
                return "release"
            return decide(v)

        release_early.algorithm_sha256 = "a" * 64
        release_early.policy_name = "early_release"
        trial = self.lab.run(dict(BASE, profile="blackout", case_id="continue", cut="A"), release_early)
        self.assertEqual(trial["manifest"]["algorithm_sha256"], release_early.algorithm_sha256)
        self.assertEqual(self.lab.summarize(trial)["policy"], "early_release")
        unit = trial["units"]["blue"]
        self.assertEqual(unit["events"][-1]["kind"], "released")
        self.assertFalse(unit["grants"])
        self.assertFalse(unit["score"]["verified"])

    def test_private_names_are_removed_and_sources_pinned(self):
        names = lambda: {n for n in sys.modules if n.startswith(("_color_card_lab_", "uav_runtime"))}
        before = names()
        self.assertIsNot(Harness(self.root)._protocol, self.lab._protocol)
        self.assertEqual(names(), before)
        from unittest.mock import patch
        with patch.object(Path, "read_bytes", return_value=b"not a source"):
            with self.assertRaisesRegex(ValueError, "source_mismatch"):
                Harness(self.root)
        self.assertEqual(names(), before)
