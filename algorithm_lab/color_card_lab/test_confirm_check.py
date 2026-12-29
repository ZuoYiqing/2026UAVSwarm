"""Audit synthetic notes using only the old seed-17 smoke case and in-memory edits."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest

from confirm_agent import Precheck
from confirm_check import verify
from confirm_loop import run_confirm
from experience import digest
from harness import Harness


HERE = Path(__file__).parent


def _packet(report, n):
    return report["transport"]["log"][report["precheck"]["sent"][n]["index"]]


@unittest.skipUnless(os.environ.get("COLOR_CARD_RUNTIME"), "needs pinned sorting-lab sources")
class ConfirmCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        h = Harness(Path(os.environ["COLOR_CARD_RUNTIME"]))
        table = json.loads((HERE / "memory_v2.json").read_bytes())["tables"]["memory"]
        policy = json.loads((HERE / "policy_v1.json").read_bytes())
        cfg = dict(seed=17, profile="limited", load="quiet", policy="bounded_local",
                   case_id="budget", slips=[["A", 1100, 12000]])

        def fixture(mode, **changes):
            agent = Precheck(mode, table, policy)
            result = run_confirm(h, dict(cfg, **changes), agent)
            result["precheck"] = agent.proof()
            return result

        cls.gate = fixture("gate")
        cls.traffic = fixture("traffic")
        cls.lost = fixture("gate", profile="blackout", slips=[])
        cls.ordinary = fixture("combined", slips=[])

    def test_real_hops_are_not_diagnostic_events_or_a_grant(self):
        report = deepcopy(self.gate)
        report["precheck"]["events"] = []
        before = deepcopy(report)
        audit = verify(report)
        self.assertEqual(report, before)
        self.assertEqual((audit["note_count"], audit["note_bytes"]), (4, 1444))
        self.assertTrue(all(audit[k] for k in (
            "offered", "asked", "ready", "confirmed", "delivered", "consumed")))
        t = audit["transfer"]
        self.assertEqual([audit["delivered_ms"], t["release_ms"], t["accepted_ms"],
                          t["progressed_ms"], t["verified_ms"]], [2600, 2800, 3100, 3200, 6100])
        # Completion time, not receipt time, determines the pinned lab deadline.
        self.assertTrue(t["by_deadline"])
        self.assertEqual(t["local_completed_ms"], 6000)

    def test_no_offer_and_real_wire_loss_are_distinct(self):
        empty = verify(self.ordinary)
        self.assertFalse(empty["offered"])
        self.assertEqual(empty["note_bytes"], 0)
        report = deepcopy(self.lost)
        report["precheck"]["events"].append({"at_ms": 2800, "reason": "accepted_precheck"})
        audit = verify(report)
        self.assertEqual(audit["note_count"], 1)
        self.assertEqual(audit["note_bytes"], _packet(report, 0)["bytes"])
        self.assertFalse(audit["asked"] or audit["delivered"] or audit["consumed"])
        self.assertIsNone(audit["delivered_ms"])

    def test_traffic_can_receive_but_not_release(self):
        audit = verify(self.traffic)
        self.assertTrue(audit["delivered"])
        self.assertFalse(audit["consumed"])
        self.assertEqual(audit["transfer"]["kind"], "none")
        report = deepcopy(self.gate)
        report["precheck"]["mode"] = "traffic"
        with self.assertRaisesRegex(ValueError, "unconfirmed_release"):
            verify(report)

    def test_late_or_duplicate_receipts_do_not_justify_transfer(self):
        # Synthetic delivery edits isolate the reader, not a new serializer run.
        report = deepcopy(self.traffic)
        _packet(report, 3).update(due_ms=[2801, 2951], seen_ms=[2900, 3000])
        audit = verify(report)
        self.assertEqual(audit["delivered_ms"], 2900)
        self.assertTrue(audit["delivered"])
        self.assertEqual(audit["note_count"], 4)
        self.assertFalse(audit["consumed"])
        report = deepcopy(self.gate)
        _packet(report, 3).update(due_ms=[2801], seen_ms=[2900])
        with self.assertRaisesRegex(ValueError, "unconfirmed_release"):
            verify(report)

    def test_reject_wrong_wire_identity_route_size_sequence_and_delivery(self):
        for mutate in (
            lambda r: _packet(r, 0).update(bytes=0),
            lambda r: _packet(r, 1).update(src="B", dst="G"),
            lambda r: _packet(r, 2).update(sent_ms=2300),
            lambda r: _packet(r, 3).update(sha256="0" * 64),
            lambda r: _packet(r, 0).update(drop_reason="disconnected", seen_ms=[], due_ms=[]),
            lambda r: _packet(r, 2).update(seen_ms=[]),
            lambda r: _packet(r, 3).update(drop_reason="seeded_loss"),
            lambda r: r["precheck"]["sent"][2]["message"].update(ready_ms=2500),
            lambda r: r["precheck"]["sent"][1]["message"].update(completed=5),
            lambda r: r["precheck"]["sent"][3]["message"].update(owner="B"),
            lambda r: r["precheck"]["sent"][0].update(index=-1),
            lambda r: r["precheck"]["sent"].reverse(),
            lambda r: r["transport"]["log"].append(_packet(r, 3)),
            lambda r: r["precheck"].update(key="another_card"),
            lambda r: r.update(execution_authorized=True),
        ):
            report = deepcopy(self.gate)
            mutate(report)
            with self.subTest(line=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                verify(report)

    def test_ready_requires_green_result_fresh_receipt_and_ground_seal(self):
        for mutate, reason in (
            (lambda r: r["units"]["green"]["events"].pop(), "green_unfinished"),
            (lambda r: r["manifest"]["slips"].append(["B", 2000, 2500]), "stale_green_ack"),
            (lambda r: r["units"]["green"]["score"].update(verified_ms=2600), "unsealed_green"),
            (lambda r: r["frames"][25]["units"][1]["ground"].update(status="known"), "unsealed_green"),
            (lambda r: r["frames"][25]["units"][0]["ground"].update(node="B"), "blue_already_closed"),
        ):
            report = deepcopy(self.gate)
            mutate(report)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                verify(report)

    def test_reconnected_sender_cannot_volunteer(self):
        report = deepcopy(self.gate)
        step = next(d for d in report["units"]["blue"]["decisions"] if d["decision"] == "release")
        step["view"]["connected"] = True
        step["input_sha256"] = digest(step["view"])
        with self.assertRaisesRegex(ValueError, "release_ineligible"):
            verify(report)

    def test_release_with_no_grant_is_not_a_successful_takeover(self):
        report = deepcopy(self.gate)
        blue = report["units"]["blue"]
        blue["grants"].clear()
        blue["decisions"] = [s for s in blue["decisions"] if s["view"]["node"] == "A"]
        blue["events"] = [e for e in blue["events"] if e["node"] == "A"]
        blue["score"].update(verified=False, verified_ms=None, by_deadline=False, local_completed_ms=None)
        audit = verify(report)
        self.assertTrue(audit["consumed"])
        self.assertTrue(audit["transfer"]["proposal"])
        self.assertFalse(any(audit["transfer"][k] for k in ("grant", "accepted", "progressed", "verified")))


if __name__ == "__main__":
    unittest.main()
