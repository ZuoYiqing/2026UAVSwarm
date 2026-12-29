"""Sorting lab hooks: old seed 17 only, no fitting or study matrix."""
import os
from pathlib import Path
import unittest

from confirm_loop import run_confirm
from decision import decide
from harness import Harness
from slips import run_case


BASE = dict(profile="clean", case_id="handoff", policy="bounded_local",
            cut="A", load="sampled", seed=17)


class Observer:
    policy_name = "confirm_observer"
    __call__ = staticmethod(decide)

    def __init__(self):
        self.bindings = []
        self.calls = {}
        self.inbox = []
        self.ledgers = {}
        self.desks = {}

    def bind(self, blue_key, green_key):
        self.bindings.append((blue_key, green_key))

    def tick(self, now, link):
        self.outbox = link
        self.calls[now] = ["tick"]

    def deliver(self, now, src, dst, msg):
        self.calls[now].append("deliver")
        self.inbox.append((now, src, dst, msg))

    def review(self, now, blue, green):
        self.calls[now].append("review")
        self.ledgers[now] = (blue.copy(), green.copy())
        # Even a badly behaved observer cannot edit the original ledgers.
        blue.clear()
        green.clear()

    def desk(self, now, worker):
        self.calls[now].append("desk")
        self.desks[now] = worker.copy()
        worker.clear()

    def finish(self, now):
        self.calls[now].append("finish")


@unittest.skipUnless(os.environ.get("COLOR_CARD_RUNTIME"), "Needs pinned Runtime research sources")
class ConfirmLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = Harness(Path(os.environ["COLOR_CARD_RUNTIME"]))

    def test_silent_observer_is_exactly_original_including_takeover_and_slips(self):
        for cfg in (BASE, dict(BASE, profile="lossy"), dict(BASE, slips=[["A", 100, 2200]])):
            with self.subTest(cfg=cfg):
                # Same policy metadata, same wire identity. Compare every other byte too.
                expected = run_case(self.h, cfg, Observer())
                observer = Observer()
                actual = run_confirm(self.h, cfg, observer)
                self.assertEqual(actual, expected)
                self.assertFalse(observer.inbox)
                blue, green = [actual["units"][k]["key"] for k in ("blue", "green")]
                self.assertEqual(observer.bindings, [(blue, green)])
                self.assertEqual(list(observer.calls), list(range(0, 12001, 100)))
                self.assertEqual(list(observer.desks), list(range(0, 12000, 200)))
                for frame in actual["frames"]:
                    t = frame["at_ms"]
                    order = ["tick", "review"] + (["desk"] if t in observer.desks else [])
                    self.assertEqual(observer.calls[t], order + ["finish"])
                    for key, seen, row in zip((blue, green), observer.ledgers[t], frame["units"]):
                        self.assertEqual(seen["key"], key)
                        self.assertEqual(set(seen), set(row["ground"]) | {"key", "terminal_sealed_ms"})
                        self.assertEqual({k: seen[k] for k in row["ground"]}, row["ground"])
                    if t in observer.desks:
                        local = frame["units"][1]["local"]
                        self.assertEqual(observer.desks[t], dict(key=green, fresh=local["connected"],
                                                                finished=local["decision"] == "done"))

    def test_notes_share_real_serializer_slips_ignore_notes_and_outage_drops_them(self):
        note = {"kind": "card_note", "message": "sample"}

        class Sender(Observer):
            def finish(self, now):
                super().finish(now)
                if now == 1200:
                    self.index = self.outbox.send(now, "G", "A", note)

        for profile in ("clean", "blackout"):
            cfg = dict(BASE, profile=profile, slips=[["A", 1100, 1500]])
            sender = Sender()
            trial = run_confirm(self.h, cfg, sender)
            tr = trial["transport"]
            self.assertEqual(set(vars(sender.outbox)), {"send"})
            row = tr["log"][sender.index]
            self.assertEqual(row["sha256"], self.h._lab.compact_digest(note))
            self.assertEqual(row["index"], sender.index)
            self.assertEqual(row["sent_ms"], 1200)
            self.assertEqual(tr["log"][sender.index-1]["bytes"], 2048)  # after background
            self.assertEqual(tr["stats"]["bytes"], sum(m["bytes"] for m in tr["log"]))
            if profile == "clean":
                self.assertGreater(tr["slipped_ack_count"], 0)
                self.assertEqual(sender.inbox, [(1300, "G", "A", note)])
                self.assertEqual(sender.calls[1300], ["tick", "deliver", "review", "finish"])
                self.assertEqual(row["seen_ms"], [1300])
            else:
                self.assertEqual(row["drop_reason"], "disconnected")
                self.assertEqual(sender.inbox, [])
                self.assertEqual(row["seen_ms"], [])

    def test_bad_sender_is_rejected_and_hooks_restored(self):
        class Invalid(Observer):
            def finish(self, now):
                self.outbox.send(now, "G", "B", {"kind": "grant"})

        lab = self.h._lab

        def hooks():
            return lab.Worker, lab.Ground, lab.LabLink, lab._snapshot, self.h._protocol.decide

        before = hooks()
        original = self.h.run(BASE)
        with self.assertRaisesRegex(ValueError, "invalid_card_note"):
            run_confirm(self.h, dict(BASE, slips=[["B", 100, 200]]), Invalid())
        with self.assertRaisesRegex(ValueError, "bounded_card_policy_required"):
            run_confirm(self.h, BASE, None)
        self.assertEqual(hooks(), before)
        self.assertEqual(self.h.run(BASE), original)


if __name__ == "__main__":
    unittest.main()
