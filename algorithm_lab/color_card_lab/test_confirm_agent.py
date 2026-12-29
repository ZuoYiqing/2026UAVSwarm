"""Handwritten desk and receipt slices only. No study inputs or runner."""
from copy import deepcopy
import unittest

from confirm_agent import Precheck, identifier
from decision import decide
from experience import fit

TABLE = {"limited/far/first": dict(support=4, choice="release", no_release="work")}
BLUE = dict(key="blue", node="A", owner_epoch=1, status="unknown", terminal_sealed_ms=None)
GREEN = dict(key="green", node="B", owner_epoch=1, status="reported_terminal", terminal_sealed_ms=2500)
DESK = dict(key="green", fresh=True, finished=True)


def view(done=5, budget=1, **flags):
    return dict(dict(unit_id="blue", node="A", owner_epoch=1, completed=done, total=12,
                     offline_budget=budget, connected=False, policy="bounded_local",
                     local_ready=True), **flags)


class Mail:
    """Nothing is delivered implicitly. Every receive is explicit in a test."""
    def __init__(self):
        self.rows = []

    def send(self, now, src, dst, msg):
        self.rows.append((src, dst, deepcopy(msg)))
        return len(self.rows) - 1


class PrecheckTests(unittest.TestCase):
    def open_offer(self, mode="gate"):
        self.box = Mail()
        self.agent = p = Precheck(mode, TABLE, fit([]))
        p.bind("blue", "green")
        for i in range(5):
            p.tick(400 * (i + 1), self.box)
            self.assertEqual(p(view(i, 2, connected=i < 4)), "work")
            p.finish(400 * (i + 1))
        p.tick(2400, self.box)
        self.assertEqual(p(view()), "wait")  # Reserve the final credit.
        self.assertEqual(self.box.rows, [])
        p.finish(2400)
        self.assertEqual(len(self.box.rows), 1)
        return p

    def receive(self, now, phase, duplicate=False):
        p = self.agent
        src, dst, msg = self.box.rows[-1]
        self.assertEqual(msg["phase"], phase)
        p.tick(now, self.box)
        p.deliver(now, src, dst, deepcopy(msg))
        if duplicate:
            p.deliver(now, src, dst, deepcopy(msg))

    def handshake(self, mode="gate", duplicate=False, desk_ms=2600):
        p = self.open_offer(mode)
        self.receive(2500, "offer", duplicate)
        p.finish(2500)
        self.receive(desk_ms, "ask", duplicate)
        p.desk(desk_ms, DESK)
        p.finish(desk_ms)
        self.receive(desk_ms + 100, "ready", duplicate)
        p.review(desk_ms + 100, BLUE, GREEN)
        p.finish(desk_ms + 100)
        self.receive(desk_ms + 200, "confirm", duplicate)
        return p

    def test_duplicate_deliveries_never_repeat_or_refresh_a_choice(self):
        for mode in ("gate", "combined"):
            p = self.handshake(mode, duplicate=True)
            self.assertEqual(p(view()), "release")
            self.assertEqual(p(view()), "work")
            proof = p.proof()
            self.assertEqual([x["index"] for x in proof["sent"]], list(range(4)))
            self.assertEqual([(s, d) for s, d, _ in self.box.rows],
                             [("A", "G"), ("G", "B"), ("B", "G"), ("G", "A")])
            reasons = [e["reason"] for e in proof["events"]]
            self.assertEqual(reasons.count("duplicate"), 4)
            self.assertEqual(reasons.count("accepted_precheck"), 1)

    def test_traffic_replays_exact_messages_without_voluntary_release(self):
        gate = self.handshake()
        self.assertEqual(gate(view()), "release")
        traffic = self.handshake("traffic")
        self.assertEqual(traffic.proof()["sent"], gate.proof()["sent"])
        self.assertEqual(traffic(view()), "work")
        self.assertEqual(traffic.events[-1]["reason"], "traffic_only")
        self.assertEqual(traffic(view(local_ready=False)), "release")

    def test_mandatory_release_always_wins_even_during_reservation(self):
        for mode in ("gate", "traffic", "combined"):
            for setup in (self.open_offer, self.handshake):
                p = setup(mode)
                self.assertEqual(p(view(local_ready=False, connected=True, budget=0)), "release")
                self.assertEqual(p.events[-1]["reason"], "mandatory")

    def test_recovery_or_changed_need_withdraws_irrevocably(self):
        for v in (view(connected=True), view(budget=0), view(budget=7), view(done=9),
                  view(done=4), view(policy="pause_on_loss")):
            with self.subTest(view=v):
                p = self.handshake()
                self.assertEqual(p(v), decide(v))
                self.assertEqual(p.events[-1]["reason"], "withdrawn")
                self.assertEqual(p(view()), "work")

    def test_expiry_rechecked_at_decision_inclusive_on_both_deadlines(self):
        for now, action in [(3000, "release"), (3200, "work")]:
            p = self.handshake()  # ready at 2600; delivered to A at 2800
            p.tick(now, self.box)
            self.assertEqual(p(view()), action)
            if action == "work":
                self.assertEqual(p.events[-1]["reason"], "expired_before_choice")
        p = self.handshake(desk_ms=3800)
        self.assertEqual(p(view()), "release")  # exactly opened + 1600
        p = self.handshake(desk_ms=3800)
        p.tick(4100, self.box)
        self.assertEqual(p(view()), "work")  # fresh desk, expired offer
        self.assertEqual(p.events[-1]["reason"], "expired_before_choice")

    def test_expired_or_absent_messages_cannot_extend_the_window(self):
        p = self.open_offer()
        self.receive(4100, "offer")
        self.assertEqual(p.events[-1]["reason"], "invalid_or_expired")
        self.assertEqual(p(view()), "work")
        self.assertEqual(p.events[-1]["reason"], "timed_out")
        p = self.open_offer()
        self.receive(2500, "offer")
        p.finish(2500)
        self.receive(2600, "ask")
        for desk in (dict(DESK, key="wrong"), dict(DESK, fresh=False), dict(DESK, finished=False)):
            p.desk(2600, desk)
            self.assertEqual(p.pending, [])
        p.tick(4100, self.box)
        p.desk(4100, DESK)
        self.assertEqual(p.events[-1]["reason"], "desk_expired")
        self.assertEqual(p.pending, [])

    def test_untrusted_envelopes_cannot_claim_or_consume_request(self):
        p = self.open_offer()
        p.tick(2500, self.box)
        src, dst, msg = self.box.rows[-1]
        for changes in (dict(key="old"), dict(green_key="other"), dict(epoch=True), dict(epoch=2),
                        dict(owner="B"), dict(peer="A"), dict(kind="ack"), dict(phase=[]),
                        dict(completed=9), dict(sent_ms=2500), dict(ready_ms=100), dict(extra=1)):
            p.deliver(2500, src, dst, dict(msg, **changes))
            self.assertEqual(p.events[-1]["reason"], "invalid_or_expired")
        p.deliver(2500, "C", dst, msg)
        p.deliver(2600, src, dst, msg)
        self.assertEqual(p.received, set())
        self.assertEqual(p.pending, [])
        p.deliver(2500, src, dst, msg)
        msg.clear()
        self.assertEqual(p.g_offer["key"], "blue")
        self.assertEqual(p.received, {"offer"})

    def test_ground_requires_matching_authority_and_sealed_fresh_green(self):
        bad_blue = [dict(BLUE, **x) for x in (dict(key="other"), dict(node="C"), dict(owner_epoch=2),
                                              dict(status="conflict"), dict(terminal_sealed_ms=2200))]
        bad_green = [dict(GREEN, **x) for x in (dict(key="other"), dict(node="C"), dict(owner_epoch=2),
                                                dict(status="unknown"), dict(terminal_sealed_ms=None),
                                                dict(terminal_sealed_ms=2900))]
        for blue, green in ([(b, GREEN) for b in bad_blue] + [(BLUE, g) for g in bad_green]):
            with self.subTest(blue=blue, green=green):
                p = self.open_offer()
                self.receive(2500, "offer")
                p.finish(2500)
                self.receive(2600, "ask")
                p.desk(2600, DESK)
                p.finish(2600)
                self.receive(2700, "ready")
                p.review(2700, blue, green)
                p.review(2700, BLUE, GREEN)  # Cannot resurrect the rejected receipt.
                self.assertEqual(p.events[-1]["reason"], "ground_withheld")
                self.assertEqual(p.pending, [])

    def test_unrelated_and_late_confirmation_cannot_reopen_closed_offer(self):
        p = self.open_offer()
        p.tick(2800, self.box)
        note = dict(self.box.rows[-1][2], phase="confirm", sent_ms=2700, ready_ms=2600)
        unrelated = dict(note, completed=4)
        unrelated["offer_id"] = identifier(unrelated)
        p.deliver(2800, "G", "A", unrelated)
        self.assertEqual(p.events[-1]["reason"], "inactive_or_wrong_offer")
        self.assertEqual(p(view(connected=True)), "work")
        p.tick(2900, self.box)
        p.deliver(2900, "G", "A", note)
        self.assertEqual(p.events[-1]["reason"], "inactive_or_wrong_offer")
        self.assertIsNone(p.a_confirm)
        self.assertEqual(p(view()), "work")

    def test_bad_clock_binding_and_attempted_reuse(self):
        p = Precheck("gate", TABLE, None)
        with self.assertRaises(ValueError):
            p.bind("blue", "blue")
        p.bind("blue", "green")
        self.assertEqual(p(view(0, 2)), "work")
        self.assertEqual(p(view(1, 1)), "work")  # No tick; cannot open a request.
        self.assertEqual(p.pending, [])
        p = self.open_offer()
        with self.assertRaises(ValueError):
            p.bind("blue", "green")
        with self.assertRaises(ValueError):
            p.tick(2400, self.box)
        self.receive(2500, "offer")
        with self.assertRaises(ValueError):
            p.tick(2600, self.box)  # Still pending: finish was omitted.


if __name__ == "__main__":
    unittest.main()
