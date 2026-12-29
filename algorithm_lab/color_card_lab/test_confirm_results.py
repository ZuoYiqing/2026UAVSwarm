"""Trial identities and sealed post-hoc control checks."""
from hashlib import sha256
import os
from pathlib import Path
import unittest

from confirm_eval import design, read, locked, HERE
from confirm_audit import read_one
from confirm_report import checked, passed, COUNTS
from decision import decide


class Design(unittest.TestCase):
    def test_frozen_inputs_and_scope(self):
        self.assertFalse(locked()["execution_authorized"])
        cases = design()["cases"]
        self.assertEqual([len(v) for v in cases.values()], [72] * 4)
        for a, b in (("fresh_native", "previous_native"), ("fresh_extended", "previous_extended")):
            self.assertTrue({c["seed"] for c in cases[a]}.isdisjoint(c["seed"] for c in cases[b]))
        self.assertFalse({c["slips"][0][1] for c in cases["fresh_extended"]}
                         & {c["slips"][0][1] for c in cases["previous_extended"]})

    def test_pass_requires_strict_improvement_and_preserved_proof(self):
        baseline = dict.fromkeys(COUNTS, 0)
        baseline.update(by_deadline=10, verified=12)
        def result(**d):
            return passed({"totals": {"B": baseline, "gate": dict(baseline, **d)}})
        self.assertFalse(result())
        self.assertFalse(result(by_deadline=11, verified=11))
        self.assertFalse(result(by_deadline=11, conflicts=1))
        self.assertTrue(result(by_deadline=11))


@unittest.skipUnless(os.getenv("COLOR_CARD_CONFIRM"), "requires sealed v3 study")
class Study(unittest.TestCase):
    def test_archive_and_paired_diagnostics(self):
        root = Path(os.environ["COLOR_CARD_CONFIRM"])
        reference = read(HERE/"confirm_reference.json")
        for filename, value in reference["files"].items():
            self.assertEqual(sha256((root/filename).read_bytes()).hexdigest(), value)
        groups = checked(root/"summary.json")["families"]
        for name, f in groups.items():
            for arm, counts in f["totals"].items():
                self.assertEqual([counts[k] for k in reference["order"]],
                                 reference["counts"][name][arm])
        rows = groups["fresh_native"]["rows"]
        diag = read(root/"diagnostic/findings.json")
        self.assertIs(diag["post_hoc"], True)
        self.assertEqual([r["index"] for r in diag["rows"]],
                         [r["index"] for r in rows if r["arms"]["gate"]["offered"]])
        for r in diag["rows"]:
            i = r["index"]
            self.assertEqual(r["config"], rows[i-1]["config"])
            for arm in ("gate", "B"):
                self.assertEqual(r["trials"][arm], rows[i-1]["arms"][arm])
            for label in ("NotesOnly", "WaitOnly"):
                trial = r["trials"][label]
                report = read_one(root/f"diagnostic/{i:02}-{label}.json.gz", trial["sha256"])
                self.assertFalse(trial["consumed"])
                if label == "WaitOnly":
                    self.assertEqual(report["precheck"]["sent"], [])
                else:
                    for u in report["units"].values():
                        for d in u["decisions"]:
                            self.assertEqual(decide(d["view"]), d["decision"])
