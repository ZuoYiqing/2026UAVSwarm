"""Transfer checks on archived seed 17 only; mutations are in-memory negative tests."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest

from transfer_metrics import trace


def _change_view(step, **fields):
    step["view"].update(fields)
    raw = json.dumps(step["view"], sort_keys=True, separators=(",", ":"))
    step["input_sha256"] = sha256(raw.encode()).hexdigest()


@unittest.skipUnless(os.environ.get("COLOR_CARD_MATRIX"), "needs archived color-card v1 matrix")
class TransferTests(unittest.TestCase):
    def old(self, profile="partition", case="handoff"):
        name = f"cards-{profile}-bounded_local-{case}-17.json"
        return json.loads((Path(os.environ["COLOR_CARD_MATRIX"]) / name).read_bytes())

    def test_distinct_stages(self):
        r = self.old()
        self.assertEqual(trace(r), dict(
            kind="mandatory", release_ms=2000, proposal=True, proposal_ms=4300,
            grant=True, grant_ms=4300, accepted=True, accepted_ms=4500,
            progressed=True, progressed_ms=4800, local_completed_ms=7600,
            verified=True, verified_ms=7700, by_deadline=False))
        # Only change the local readiness input on a copy to exercise classification.
        release = next(x for x in r["units"]["blue"]["decisions"] if x["decision"] == "release")
        _change_view(release, local_ready=True)
        self.assertEqual(trace(r)["kind"], "voluntary")

    def test_no_transfer_or_missing_grant(self):
        ordinary = trace(self.old("clean", "continue"))
        self.assertEqual(ordinary["kind"], "none")
        self.assertTrue(ordinary["by_deadline"])
        self.assertFalse(ordinary["accepted"])
        self.assertIsNone(ordinary["release_ms"])
        cut = trace(self.old("blackout"))
        self.assertEqual(cut["kind"], "mandatory")
        self.assertFalse(cut["proposal"] or cut["grant"] or cut["verified"])

    def test_issued_is_not_accepted_and_accepted_is_not_work(self):
        r = self.old()
        blue = r["units"]["blue"]
        blue["decisions"] = [d for d in blue["decisions"] if d["view"]["node"] == "A"]
        blue["events"] = [e for e in blue["events"] if e["node"] == "A" or e["kind"] == "accepted"]
        blue["score"].update(local_completed_ms=None, verified=False, verified_ms=None)
        self.assertTrue(trace(r)["accepted"])
        self.assertFalse(trace(r)["progressed"])
        blue["events"].pop()
        self.assertTrue(trace(r)["grant"])
        self.assertFalse(trace(r)["accepted"])
        blue["grants"].clear()
        self.assertTrue(trace(r)["proposal"])
        self.assertFalse(trace(r)["grant"])

    def test_illegal_successor_choices(self):
        for change in ({"offline_budget": 1}, {"connected": False}, {"node": "A"},
                       {"owner_epoch": 1}, {"completed": 0}):
            report = self.old()
            first = next(d for d in report["units"]["blue"]["decisions"] if d["view"]["node"] == "B")
            _change_view(first, **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                trace(report)
        first["decision"] = "release"
        _change_view(first, completed=4)
        with self.assertRaisesRegex(ValueError, "second_release"):
            trace(report)

    def test_impossible_chain_or_verdict(self):
        trial = self.old()
        for mutate in (
            lambda b: b["events"].pop(5),  # Remove release.
            lambda b: b["events"].insert(6, b["events"][4]),  # A progress after release.
            lambda b: b["grants"].clear(),  # B accepted without a grant.
            lambda b: b["proposals"].append(b["proposals"][0]),
            lambda b: b["grants"].append(b["grants"][0]),
            lambda b: b["grants"][0].update(completed=0),
            lambda b: b["events"][6].update(at_ms=4300),  # Grant cannot arrive in its own tick.
            lambda b: b["events"].append(b["events"][6]),
            lambda b: b["proposals"][0].update(at_ms=4400),
            lambda b: b["score"].update(verified_ms=7500),
            lambda b: b["score"].update(by_deadline=True),
            lambda b: b["decisions"][1].update(at_ms=400),
        ):
            r = deepcopy(trial)
            mutate(r["units"]["blue"])
            with self.subTest(line=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                trace(r)
