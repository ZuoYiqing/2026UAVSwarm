"""Card-memory boundary checks: hand-authored views and design metadata only."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from card_memory import CardMemory, fit
from decision import decide
from experience import digest
import memory_fit


def blue(completed=0, credit=12, connected=False, **changes):
    return dict({"node": "A", "unit_id": "blue", "owner_epoch": 1, "total": 12,
                 "completed": completed, "offline_budget": credit, "local_ready": True,
                 "policy": "bounded_local", "connected": connected}, **changes)


def score(verified=3, timely=2, observed=1, cost=1):
    return dict(verified=verified, by_deadline=timely, observed_by_deadline=observed,
                negative_offline_work=-cost)


def rows(n=4, *, key="covered/far/first", work=None, wait=None, release=None):
    return [dict(index=i, key=key, arms=dict(work=work or score(), wait=wait or score(),
                                            release=release or score())) for i in range(n)]


class CardMemoryTests(unittest.TestCase):
    def test_first_and_second_tick_once_per_unit(self):
        early = CardMemory("early", probe="wait")
        later = CardMemory("memory", probe="wait")
        self.assertEqual(early(blue()), "wait")
        self.assertEqual(later(blue()), "work")
        self.assertEqual(early(blue()), "work")
        self.assertEqual(later(blue(1, 11)), "wait")
        self.assertEqual(later(blue(1, 11)), "work")
        self.assertEqual((early.record["step"], later.record["step"]), (1, 2))
        self.assertEqual(later.record["input_digest"], digest(blue(1, 11)))

    def test_recovery_resets_streak_peer_does_not_count(self):
        local = CardMemory("memory", probe="release")
        self.assertEqual(local(blue()), "work")
        for peer in (blue(node="B", unit_id="green"), blue(node="C", unit_id="red"),
                     blue(node="B", owner_epoch=2, credit=0), blue(owner_epoch=2)):
            self.assertEqual(local(peer), decide(peer))
        self.assertEqual(local(blue(1, 11, True)), "work")
        self.assertEqual(local(blue(2, 11)), "work")
        self.assertIsNone(local.record)
        self.assertEqual(local(blue(3, 10)), "release")
        self.assertEqual((local.record["step"], local.record["streak"], local.record["key"]),
                         (4, 2, "covered/far/recovered"))

    def test_missing_or_corrupt_history_disables_optional_choice(self):
        for second in (blue(0, 12), blue(2, 10), blue(1, 12), blue(1, 11, total=13)):
            local = CardMemory("memory", probe="release")
            self.assertEqual(local(blue()), "work")
            self.assertEqual(local(second), decide(second))
            self.assertEqual(local(blue(1, 11)), "work")
            self.assertIsNone(local.record)
        restarted = CardMemory("early", probe="release")
        self.assertEqual(restarted(blue(5, 7)), "work")
        self.assertIsNone(restarted.record)

    def test_baseline_constraints_and_missing_support(self):
        for table in ({}, fit(rows(3, release=score(timely=3))),
                      fit(rows(key="limited/far/first", release=score(timely=3)))):
            local = CardMemory("memory", table)
            for v in (blue(), blue(1, 11), blue(2, 10)):
                self.assertEqual(local(v), decide(v))
        for v in (blue(credit=0), blue(policy="pause_on_loss"), blue(local_ready=False),
                  blue(credit=0, local_ready=False), blue(connected=True)):
            local = CardMemory("early", probe="wait")
            self.assertEqual(local(v), decide(v))
            self.assertIsNone(local.record)

    def test_no_leaked_context_or_mutation(self):
        view = blue()
        saved = deepcopy(view)
        local = CardMemory("memory", probe="wait")
        for forbidden in ("seed", "profile", "slips", "other_nodes", "at_ms", "future"):
            with self.assertRaises(ValueError):
                local(dict(view, **{forbidden: 1}))
        self.assertEqual(local(view), "work")
        self.assertEqual(view, saved)
        self.assertEqual(local(blue(1, 11)), "wait")
        self.assertEqual(local.record["step"], 2)

    def test_no_release_ablation_preserves_mandatory_release(self):
        table = fit(rows(wait=score(observed=2), release=score(timely=3)))
        for mode, expected in (("memory", "release"), ("memory_no", "wait")):
            local = CardMemory(mode, table)
            self.assertEqual(local(blue()), "work")
            self.assertEqual(local(blue(1, 11)), expected)
            self.assertEqual(local(blue(1, 11, local_ready=False)), "release")
        bad = deepcopy(table)
        bad["covered/far/first"]["no_release"] = "release"
        with self.assertRaises(ValueError):
            local = CardMemory("memory_no", bad)
            local(blue())
            local(blue(1, 11))

    def test_sparse_near_context_does_not_share_far_evidence(self):
        local = CardMemory("memory", fit(rows(release=score(timely=3))))
        for step in range(8):
            self.assertEqual(local(blue(step, 2, True)), "work")
        self.assertEqual(local(blue(8, 2)), "work")
        self.assertEqual(local(blue(9, 1)), "work")
        self.assertEqual(local.record["key"], "limited/near/first")
        self.assertEqual(local.record["support"], 0)


class FitTests(unittest.TestCase):
    def test_rank_support_tie_and_irreversible_choice(self):
        def winner(samples):
            return fit(samples)["covered/far/first"]["choice"]
        self.assertEqual(winner(rows(3, release=score(timely=3))), "work")
        self.assertEqual(winner(rows()), "work")
        self.assertEqual(winner(rows(wait=score(cost=0))), "wait")
        self.assertEqual(winner(rows(release=score(observed=2, cost=0))), "work")
        self.assertEqual(winner(rows(wait=score(timely=3), release=score(timely=3, observed=3))), "wait")
        self.assertEqual(winner(rows(release=score(timely=3))), "release")
        samples = rows(work=score(2, 2), wait=score(2, 2), release=score(3, 1))
        self.assertEqual(winner(samples), "release")
        self.assertEqual(fit(samples), fit(list(reversed(samples))))
        with self.assertRaises(ValueError):
            fit(samples + [dict(samples[0], key="limited/far/first")])

    def test_prefix_excludes_future_but_covers_peers_and_seen_ack(self):
        t = 800
        d = dict(at_ms=t, view=blue(1, 11), input_sha256=digest(blue(1, 11)), decision="wait")
        hit = dict(step=1, input_digest=d["input_sha256"], choice="wait", key="covered/far/first")
        unit = dict(decisions=[d], events=[dict(at_ms=400), dict(at_ms=t)],
                    grants=[], received=[dict(seen_ms=t), dict(seen_ms=t+1)])
        r = dict(units={key: deepcopy(unit) for key in ("blue", "green", "red")},
                 transport=dict(log=[dict(sent_ms=400, sha256="msg", seen_ms=[t, t+10])]))
        original = memory_fit.prefix(r, hit)
        r["units"]["blue"]["events"][1]["outcome"] = "after_decision"
        r["units"]["green"]["received"][1]["value"] = 1234
        r["transport"]["log"][0]["seen_ms"][1] += 100
        self.assertEqual(memory_fit.prefix(r, hit), original)
        for field in ("events", "received"):
            altered = deepcopy(r)
            altered["units"]["green"][field][0]["value"] = "changed"
            self.assertNotEqual(memory_fit.prefix(altered, hit), original)
        for changed in (dict(hit, input_digest="other"), dict(hit, choice="release")):
            with self.assertRaises(ValueError):
                memory_fit.prefix(r, changed)

        r["units"]["blue"]["decisions"][0]["view"]["completed"] = 3
        with self.assertRaisesRegex(ValueError, "probe_position_changed"):
            memory_fit.prefix(r, hit)

    def test_snapshot_is_private_no_probes_in_no_release_arm(self):
        table = fit(rows(release=score(timely=3)))
        local = CardMemory("memory", table)
        table["covered/far/first"]["choice"] = "wait"
        self.assertEqual(local(blue()), "work")
        self.assertEqual(local(blue(1, 11)), "release")
        for probe in ("work", "wait", "release"):
            with self.assertRaisesRegex(ValueError, "invalid_probe"):
                CardMemory("memory_no", probe=probe)
        with self.assertRaisesRegex(ValueError, "invalid_probe"):
            CardMemory("memory", table, probe="wait")

    def test_protocol_partitions_do_not_share_a_deck(self):
        # Design inspection only; don't admit any actual trial here.
        with patch.object(memory_fit, "run_case", side_effect=AssertionError), \
                patch.object(memory_fit.Harness, "run", side_effect=AssertionError):
            p = memory_fit.plan()
        groups = [p[k] for k in ("development", "native", "extended")]
        self.assertEqual(list(map(len, groups)), [252, 72, 72])
        self.assertIs(p["authorized"], False)
        self.assertEqual(len({digest(c) for g in groups for c in g}), 396)
        decks = [{c["seed"] % 41 for c in group} for group in groups]
        self.assertEqual(list(map(len, decks)), [27, 8, 6])
        self.assertEqual(set.union(*decks), set(range(41)))
        starts = [{a for c in group for _, a, _ in c.get("slips", [])} for group in groups]
        self.assertTrue(starts[0] and starts[2] and not starts[1])
        self.assertTrue(starts[0].isdisjoint(starts[2]))
        with patch.object(Path, "read_bytes", return_value=b"{}"), \
                self.assertRaisesRegex(ValueError, "design_changed"):
            memory_fit.plan()

    def test_load_rechecks_inputs_fingerprint_and_refits(self):
        samples = {"early": rows(), "memory": rows(release=score(timely=3))}
        raw = json.dumps(samples).encode()
        tables = {mode: fit(data) for mode, data in samples.items()}
        sources = {"source": "fixture"}
        memory = dict(protocol_sha256=memory_fit.PLAN_SHA, sources=sources, tables=tables,
                      execution_authorized=False, evidence_sha256=sha256(raw).hexdigest())

        def load(expected=None, evidence=raw, **changes):
            data = json.dumps(dict(memory, **changes)).encode()
            with patch.object(Path, "read_bytes", side_effect=[data, evidence]), \
                    patch.object(memory_fit, "fingerprints", return_value=sources):
                return memory_fit.load_memory(Path("memory-fixture"),
                                              expected or sha256(data).hexdigest())

        self.assertEqual(load(), tables)
        forged = deepcopy(tables)
        forged["memory"]["covered/far/first"]["choice"] = "wait"
        for change in (dict(expected="other"), dict(evidence=raw + b" "),
                       dict(sources={}), dict(protocol_sha256="other"),
                       dict(execution_authorized=True), dict(tables=forged)):
            with self.subTest(change=list(change)), self.assertRaisesRegex(ValueError, "memory_mismatch"):
                load(**change)


if __name__ == "__main__":
    unittest.main()
