"""Hand-built local observations only: no matrix, trial runner or trained table."""
from copy import deepcopy
import unittest

from adaptive_agent import Selector


PRIOR = {"limited/far/first": dict(support=4, choice="release", no_release="work")}


def view(unit="blue", done=0, credit=2, **changes):
    node, total = {"blue": ("A", 12), "green": ("B", 6), "red": ("C", 8)}[unit]
    return dict(dict(node=node, unit_id=unit, owner_epoch=1, completed=done, total=total,
                     offline_budget=credit, policy="bounded_local", connected=False,
                     local_ready=True), **changes)


class Mail:
    """Record sends only. Nothing reaches an inbox without an explicit receive."""
    def __init__(self):
        self.sent = []

    def send(self, now, src, dst, message):
        self.sent.append((src, dst, deepcopy(message)))
        return len(self.sent) - 1


class SelectorTests(unittest.TestCase):
    def start(self, choice, mode="adaptive", prior=PRIOR):
        self.mail = Mail()
        self.p = Selector({"blue/short/far": dict(support=4, choice=choice)}, prior, mode)
        self.p.bind("blue-id", "green-id")

    def step(self, now, *inputs):
        before = deepcopy(inputs)
        self.p.tick(now, self.mail)
        results = [self.p(v) for v in inputs]
        self.p.finish(now)
        self.assertEqual(before, inputs)
        return results[0] if len(inputs) == 1 else results

    def opened(self, choice="offer1", mode="adaptive"):
        self.start(choice, mode)
        self.assertEqual(self.step(400, view()), "work")
        self.assertEqual(self.mail.sent, [])
        self.assertEqual(self.step(800, view(done=1, credit=1)), "wait")
        self.assertEqual(len(self.mail.sent), int(mode != "wait_only"))

    def receive(self, now, phase):
        src, dst, msg = self.mail.sent[-1]
        self.assertEqual(msg["phase"], phase)
        self.p.tick(now, self.mail)
        self.p.deliver(now, src, dst, deepcopy(msg))

    def answer(self, desk_at=1000):
        self.receive(900, "offer")
        self.p.finish(900)
        # Even when G's response is delayed, preserve every required A step.
        for t in range(1200, desk_at, 400):
            self.assertEqual(self.step(t, view(done=1, credit=1)), "wait")
        self.receive(desk_at, "ask")
        self.p.desk(desk_at, dict(key="green-id", fresh=True, finished=True))
        self.p.finish(desk_at)
        self.receive(desk_at + 100, "ready")
        self.p.review(desk_at + 100,
                      dict(key="blue-id", node="A", owner_epoch=1,
                           status="known", terminal_sealed_ms=None),
                      dict(key="green-id", node="B", owner_epoch=1,
                           status="reported_terminal", terminal_sealed_ms=desk_at))
        self.p.finish(desk_at + 100)

    def test_desks_are_independent_and_evidence_cannot_rewrite_state(self):
        table = {"green/short/far": dict(support=4, choice="wait2"),
                 "blue/short/far": dict(support=4, choice="wait1")}
        self.p, self.mail = Selector(table, PRIOR), Mail()
        self.p.bind("blue-id", "green-id")
        table["green/short/far"]["choice"] = "work"
        self.assertEqual(self.step(400, view("green"), view(), view("red")), ["wait", "wait", "work"])
        copy = self.p.evidence()
        copy[0].update(cap=0, waited=100)
        self.assertEqual(self.step(800, view("green"), view(), view("red", 1, 1)), ["wait", "work", "work"])
        self.assertEqual(self.step(1200, view("green"), view(done=1, credit=1)), ["work", "work"])
        self.assertEqual({r["unit"]: r["waited"] for r in self.p.evidence()},
                         {"green": 2, "blue": 1, "red": 0})
        self.assertEqual(self.mail.sent, [])

    def test_actual_wait_cap_one_to_four_and_no_renewal(self):
        for cap in range(1, 5):
            for action in ("wait", "offer"):
                for mode in ("adaptive", "wait_only"):
                    with self.subTest(action=action, cap=cap, mode=mode):
                        self.start(action + str(cap), mode)
                        offering = action == "offer"
                        if offering:
                            self.assertEqual(self.step(400, view()), "work")
                        v = view(done=int(offering), credit=2 - int(offering))
                        start = 800 if offering else 400
                        answers = [self.step(start + i * 400, v) for i in range(cap + 1)]
                        self.assertEqual(answers, ["wait"] * cap + ["work"])
                        self.assertEqual(self.p.evidence()[0]["waited"], cap)
                        self.assertEqual(len(self.mail.sent), int(offering and mode != "wait_only"))
                        # The one episode cannot renew after a reconnect and a new gap.
                        next_view = view(done=v["completed"] + 1, credit=v["offline_budget"] - 1)
                        self.assertEqual(self.step(start + (cap+1)*400, dict(next_view, connected=True)), "work")
                        again = dict(next_view, completed=next_view["completed"] + 1)
                        self.assertEqual(self.step(start + (cap+2)*400, again), "wait" if offering else "work")
                        self.assertEqual(self.p.evidence()[0]["waited"], cap)

    def test_offer_cap_counts_only_actual_wait_not_first_work_or_regular_progress(self):
        self.start("offer1")
        self.assertEqual(self.step(400, view(credit=3)), "work")
        self.assertEqual(self.step(800, view(done=1, credit=2)), "work")
        self.assertEqual(self.p.evidence()[0]["waited"], 0)
        self.assertEqual(self.step(1200, view(done=2, credit=1)), "wait")
        self.assertEqual(self.step(1600, view(done=2, credit=1)), "work")
        self.assertEqual(self.step(2000, view(done=3, credit=0)), "wait")
        self.assertEqual(self.p.evidence()[0]["waited"], 1)

    def test_confirmation_exactly_at_local_or_offer_cap(self):
        for mode in ("adaptive", "inquiry"):
            for cap in (1, 4):
                with self.subTest(mode=mode, cap=cap):
                    self.opened("offer" + str(cap), mode)
                    at = 800 + cap * 400
                    self.answer(at - 200)
                    self.receive(at, "confirm")
                    self.assertEqual(self.p(view(done=1, credit=1)), "release" if mode == "adaptive" else "work")
                    self.p.finish(at)
                    self.assertEqual(self.p.evidence()[0]["waited"], cap)
                    self.assertEqual([m["phase"] for _, _, m in self.mail.sent],
                                     ["offer", "ask", "ready", "confirm"])

    def test_delivered_confirmation_can_expire_before_local_choice(self):
        self.opened("offer3")
        self.answer()
        self.assertEqual(self.step(1200, view(done=1, credit=1)), "wait")
        # B sent readiness at t=1000. Valid at delivery; stale on the next local choice.
        self.receive(1300, "confirm")
        self.p.finish(1300)
        self.assertEqual(self.step(1600, view(done=1, credit=1)), "work")
        self.assertEqual(self.p.evidence()[0]["status"], "expired_before_choice")

    def test_recovery_and_mandatory_release_override_even_confirmed_offers(self):
        for ready, connected, expected in ((True, True, "work"), (False, False, "release"),
                                           (False, True, "release")):
            with self.subTest(ready=ready, connected=connected):
                self.opened("offer3")
                self.answer()
                self.receive(1200, "confirm")
                self.assertEqual(self.p(view(done=1, credit=1, local_ready=ready,
                                             connected=connected)), expected)
                self.p.finish(1200)
                self.assertEqual(self.p.evidence()[0]["status"], "withdrawn" if ready else "mandatory")
                if ready:
                    self.assertEqual(self.step(1600, view(done=2, credit=1)), "work")
                self.assertEqual(len(self.mail.sent), 4)

    def test_plain_wait_stops_on_recovery_or_forced_release(self):
        for ready in (True, False):
            self.start("wait4")
            self.assertEqual(self.step(400, view()), "wait")
            self.assertEqual(self.step(800, view(connected=True, local_ready=ready)),
                             "work" if ready else "release")
            self.assertEqual(self.p.evidence()[0]["waited"], 1)
            if ready:
                self.assertEqual(self.step(1200, view(done=1)), "work")
            self.assertEqual(self.mail.sent, [])

    def test_no_offer_on_nonconsecutive_or_newly_covered_opportunity(self):
        for second, v, expected in (
            (1200, view(done=1, credit=1), "work"),
            (800, view(done=1, credit=1, connected=True), "work"),
            (800, view(done=1, credit=1, local_ready=False), "release"),
        ):
            self.start("offer4")
            self.assertEqual(self.step(400, view()), "work")
            self.assertEqual(self.step(second, v), expected)
            self.assertEqual(self.mail.sent, [])
        self.start("offer4")
        # Four remaining before the first credit. Only three when the offer is due.
        self.assertEqual(self.step(400, view(total=4)), "work")
        self.assertEqual(self.step(800, view(done=1, credit=1, total=4)), "work")
        self.assertEqual(self.mail.sent, [])
        self.start("offer4", prior={})
        self.assertEqual(self.step(400, view()), "work")
        self.assertEqual(self.step(800, view(done=1, credit=1)), "work")
        self.assertEqual(self.mail.sent, [])

    def test_zero_credit_successor_never_inherits_original_desk_policy(self):
        self.opened()
        self.answer()
        self.receive(1200, "confirm")
        self.assertEqual(self.p(view(done=1, credit=1)), "release")
        self.p.finish(1200)
        original = self.p.evidence()
        b = view(done=1, node="B", owner_epoch=2, credit=0)
        self.assertEqual(self.step(1600, b), "wait")
        self.assertEqual(self.step(2000, dict(b, connected=True)), "work")
        self.assertEqual(self.step(2400, dict(b, completed=2)), "wait")
        self.assertEqual(self.p.evidence(), original)

    def test_wrong_holder_cold_start_and_divergent_progress_cannot_start_or_resume(self):
        self.start("wait4")
        self.assertEqual(self.step(400, view(node="C")), "work")
        self.assertEqual(self.step(800, view(done=3)), "work")
        self.assertEqual(self.step(1200, view()), "work")
        self.assertEqual(self.p.evidence(), [])
        for changed in (view(credit=3), view(done=2), view(total=10)):
            self.start("wait4")
            self.assertEqual(self.step(400, view()), "wait")
            self.assertEqual(self.step(800, changed), "work")
            self.assertEqual(self.step(1200, view()), "work")
            self.assertEqual(self.p.evidence()[0]["waited"], 1)

    def test_new_task_must_use_new_state_and_old_mail_does_not_cross(self):
        self.opened()
        self.answer()
        other = Selector({"blue/short/far": dict(support=4, choice="offer1")}, PRIOR)
        with self.assertRaises(ValueError):
            self.p.bind("blue-2", "green-2")
        other.bind("blue-2", "green-2")
        self.assertEqual(other.evidence(), [])
        old = self.mail.sent[-1]
        self.mail, self.p = Mail(), other
        self.assertEqual(self.step(400, view()), "work")
        self.assertEqual(self.step(800, view(done=1, credit=1)), "wait")
        other.tick(1200, self.mail)
        other.deliver(1200, *old)
        self.assertEqual(other(view(done=1, credit=1)), "work")
        other.finish(1200)
        self.assertEqual(len(self.mail.sent), 1)

    def test_unsupported_choices_or_missing_support_never_force_an_offer(self):
        for table in ({}, {"blue/short/far": dict(choice="offer4", support=3)}):
            self.p, self.mail = Selector(table, PRIOR), Mail()
            self.p.bind("blue-id", "green-id")
            self.assertEqual(self.step(400, view()), "work")
            self.assertEqual(self.step(800, view(done=1, credit=1)), "work")
            self.assertEqual(self.mail.sent, [])
        for key, v in (("red/short/far", view("red")), ("green/short/far", view("green")),
                       ("blue/covered/far", view(credit=12)), ("blue/short/near", view(total=3))):
            with self.subTest(key=key):
                p = Selector({key: dict(support=4, choice="offer1")}, PRIOR)
                with self.assertRaisesRegex(ValueError, "choice_not_available"):
                    p(v)


if __name__ == "__main__":
    unittest.main()
