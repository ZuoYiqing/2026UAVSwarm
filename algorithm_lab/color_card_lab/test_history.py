"""Read-only matrix checks. Set COLOR_CARD_MATRIX to the v1 matrix-01 directory."""
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from history import MATRIX_SHA256, _check_report, _read, load_pairs


class PinnedHistoryTests(unittest.TestCase):
    def test_changed_index_rejected_before_reading_any_run(self):
        with patch.object(Path, "read_bytes", return_value=b"{}") as read:
            with self.assertRaisesRegex(ValueError, "history_digest_mismatch"):
                load_pairs(Path("untrusted"))
            read.assert_called_once_with()

    def test_changed_run_and_live_flags_rejected(self):
        sample = b'{"live":false,"execution_authorized":true}'
        with patch.object(Path, "read_bytes", return_value=sample):
            with self.assertRaisesRegex(ValueError, "history_digest_mismatch"):
                _read(Path("sample.json"), MATRIX_SHA256)
            with self.assertRaisesRegex(ValueError, "not_offline_history"):
                _read(Path("sample.json"), sha256(sample).hexdigest())


@unittest.skipUnless(os.environ.get("COLOR_CARD_MATRIX"), "requires COLOR_CARD_MATRIX")
class OriginalStudyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(os.environ["COLOR_CARD_MATRIX"])

    def test_original_pairs(self):
        pairs = load_pairs(self.root)
        self.assertEqual(len(pairs), 72)
        self.assertEqual(sum(len(u["decisions"]) for pair in pairs for run in pair
                             for u in run["units"].values()), 4505)
        for pause, bounded in pairs:
            self.assertEqual(pause["manifest"]["policy"], "pause_on_loss")
            self.assertEqual(bounded["manifest"]["policy"], "bounded_local")
        counterexample, = [(a, b) for a, b in pairs
                           if a["manifest"]["run_id"] == "cards-lossy-pause_on_loss-handoff-18"]
        self.assertEqual([r["units"]["blue"]["score"]["local_completed_ms"]
                          for r in counterexample], [6000, 6400])

    def test_crosschecks_on_in_memory_copies(self):
        row = json.loads((self.root / "matrix.json").read_bytes())["rows"][0]
        data = (self.root / (row["run_id"] + ".json")).read_bytes()
        for field, expected in (("manifest", "manifest"), ("decision", "decision"),
                                ("digest", "decision"), ("unit", "score"), ("summary", "summary")):
            with self.subTest(field=field):
                report = json.loads(data)
                unit = report["units"]["blue"]
                if field == "manifest":
                    report["manifest"]["model_called"] = True
                elif field == "decision":
                    unit["decisions"][0]["decision"] = "wait"
                elif field == "digest":
                    unit["decisions"][0]["view"]["completed"] += 1
                elif field == "unit":
                    unit["score"]["local_completed_ms"] = None
                else:
                    report["summary"]["verified"] += 1
                with self.assertRaisesRegex(ValueError, f"history_{expected}_mismatch"):
                    _check_report(report, row)
