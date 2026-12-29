"""Frozen V2 study: lightweight offline tests plus optional archive checks."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest

from memory_audit import FROZEN, audit, audit_raw
from memory_fit import HERE, PLAN_SHA, plan, load_memory
from memory_report import COUNTS, decision_counts, passes, read_summary
from hashlib import sha256


class EvidenceTests(unittest.TestCase):
    def test_committed_memory_is_frozen(self):
        raw = (HERE/"memory_v2.json").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(sha256(raw).hexdigest(), FROZEN)
        self.assertEqual(json.loads(raw)["protocol_sha256"], PLAN_SHA)
        self.assertFalse(json.loads(raw)["execution_authorized"])

    def test_no_claim_from_equal_deadlines_or_less_proof(self):
        b = dict(dict.fromkeys(COUNTS, 0), local_finished=3, by_deadline=2, verified=3)
        def ok(**changes):
            return passes({"totals": {"B": b, "memory": dict(b, **changes)}})
        self.assertFalse(ok())
        self.assertFalse(ok(by_deadline=3, verified=2))
        self.assertFalse(ok(by_deadline=3, conflicts=1))
        self.assertFalse(ok(by_deadline=3, score_faults=1))
        self.assertTrue(ok(by_deadline=3))

    def test_denominator_does_not_drop_rejected_release(self):
        def row(kind, good):
            t = dict(kind=kind, proposal=True, grant=good, accepted=good,
                     progressed=good, verified=good, by_deadline=False)
            return {"arms": {"memory": {"transfer": t}}}
        cases = [row("voluntary", True), row("voluntary", False), row("mandatory", True)]
        self.assertEqual(decision_counts(cases, "memory"), [2, 2, 1, 1, 1, 1, 0, 1])


@unittest.skipUnless(os.getenv("COLOR_CARD_MEMORY"), "requires the v2 raw archive")
class FullArchiveTests(unittest.TestCase):
    def test_all_raw_decisions_and_exact_pairings(self):
        self.assertEqual(audit(Path(os.environ["COLOR_CARD_MEMORY"])), 864)

    def test_reject_altered_views_or_evidence(self):
        root = Path(os.environ["COLOR_CARD_MEMORY"])
        tables = load_memory(root, FROZEN)
        row = read_summary(root/"summary.json")["families"]["extended"]["rows"][0]
        raw = json.loads((root/"extended/01-memory.json").read_bytes())
        stats, cfg = row["arms"]["memory"], plan()["extended"][0]
        for field in ("cards", "source", "evidence"):
            altered = deepcopy(raw)
            if field == "cards":
                altered["units"]["green"]["cards"][0] += 1
            elif field == "source":
                altered["manifest"]["policy"] = "bounded_local"
            else:
                altered["units"]["green"]["decisions"][0]["view"]["future"] = True
            with self.subTest(field=field), self.assertRaises(ValueError):
                audit_raw(altered, "memory", stats, cfg, tables)


if __name__ == "__main__":
    unittest.main()
