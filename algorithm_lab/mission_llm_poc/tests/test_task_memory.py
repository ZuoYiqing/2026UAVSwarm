from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from uavswarm_llm_lab.task_memory import Scene, Task, TaskMemory

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT.parents[1] / "frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json"
DATA = json.loads(CATALOG.read_text(encoding="utf-8"))
RUNWAY, TOWER, BRIDGE, STADIUM, RIVER = (row["entity_id"] for row in DATA["catalog"])


class TestTaskMemory(unittest.TestCase):
    def setUp(self):
        self.scene = Scene(DATA)
        self.memory = TaskMemory(self.scene)

    def accept(self, line):
        proposal = self.memory.preview(line)
        self.assertIsNotNone(proposal.candidate, proposal.question)
        self.memory.confirm(proposal, current_scene=self.scene)
        return self.memory.confirmed

    def test_no_write_until_explicit_confirmation(self):
        p = self.memory.preview("核对测控塔")
        self.assertEqual(self.memory.confirmed, Task())
        self.assertEqual(self.memory.revision, 0)
        self.memory.confirm(p, current_scene=self.scene)
        self.assertEqual(self.memory.confirmed, Task((TOWER,)))
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.memory.confirm(p, current_scene=self.scene)

    def test_supersession_and_forgery(self):
        first = self.memory.preview("核对测控塔")
        latest = self.memory.preview("核对滨河立交")
        unrelated = TaskMemory(self.scene).preview("核对滨河立交")
        for candidate in [first, unrelated, deepcopy(latest)]:
            with self.assertRaisesRegex(ValueError, "STALE"):
                self.memory.confirm(candidate, current_scene=self.scene)
        self.assertEqual(self.memory.revision, 0)

    def test_different_map_or_silent_catalog_edit(self):
        changed = deepcopy(DATA)
        changed["catalog"][0]["aliases"].append("新增名称")
        for other in [dict(DATA, map_version="next"), dict(DATA, scene_id="other"),
                      dict(DATA, catalog_id="other"), changed]:
            proposal = self.memory.preview("核对园区跑道")
            with self.assertRaisesRegex(ValueError, "SCENE_CHANGED"):
                self.memory.confirm(proposal, current_scene=Scene(other))
            self.assertEqual(self.memory.revision, 0)

    def test_no_bleed_or_implicit_io(self):
        with patch("socket.socket", side_effect=AssertionError), patch("builtins.open", side_effect=AssertionError):
            self.accept("巡检园区跑道和测控塔")
            self.assertIsNone(TaskMemory(self.scene).preview("顺序对调").candidate)
            self.assertEqual(self.accept("顺序对调").targets, (TOWER, RUNWAY))

    def test_role_preservation_and_failed_edit(self):
        self.accept("核对测控塔和滨河体育场")
        self.accept("测控塔只用来定位，不用核对")
        expected = Task((STADIUM,), (TOWER,), (TOWER,))
        for line in ["追加测控塔", "追加青岚河", "把刚才排除的那个再加回来",
                     "体育场不用核对了", "先停下，再把另一个加进来", "追加老码头", ""]:
            p = self.memory.preview(line)
            self.assertIsNone(p.candidate)
            self.assertTrue(p.question)
            with self.assertRaisesRegex(ValueError, "CLARIFICATION"):
                self.memory.confirm(p, current_scene=self.scene)
            self.assertEqual((self.memory.confirmed, self.memory.revision), (expected, 2))
        self.assertEqual(self.accept("再加上园区跑道"), Task((STADIUM, RUNWAY), (TOWER,), (TOWER,)))

    def test_clarification_invalidates_pending_change(self):
        self.accept("巡检园区跑道和测控塔")
        pending = self.memory.preview("顺序对调")
        self.assertIsNone(self.memory.preview("只保留那个").candidate)
        with self.assertRaisesRegex(ValueError, "STALE"):
            self.memory.confirm(pending, current_scene=self.scene)
        self.assertEqual(self.memory.revision, 1)

    def test_only_means_only(self):
        self.accept("只核对滨河立交")
        self.assertIsNone(self.memory.preview("再加上园区跑道").candidate)
        self.assertEqual(self.memory.confirmed, Task((BRIDGE,), only_listed_targets=True))

    def test_no_reference_as_destination(self):
        self.assertEqual(self.memory.preview("巡检青岚河").reason_code, "TARGET_REFERENCE_ONLY")
        self.assertIsNone(self.memory.preview("巡检青岚河和园区跑道").candidate)
        self.assertEqual(self.accept("核对体育场跑道").targets, (STADIUM,))

    def test_exclusive_group_and_ambiguous_alias(self):
        data = deepcopy(DATA)
        for row in data["catalog"][:2]:
            row["exclusive_group"] = "campus"
            row["aliases"].append("园区地点")
        self.scene = Scene(data)
        self.memory = TaskMemory(self.scene)
        self.accept("核对园区跑道")
        self.assertEqual(self.memory.preview("追加测控塔").reason_code, "CONFLICTING_TARGETS")
        self.assertIsNone(self.memory.preview("追加园区地点").candidate)

    def test_minimal_pairs(self):
        for a, b in [(TOWER, RUNWAY), (RUNWAY, TOWER)]:
            self.setUp()
            self.accept(f"先检查{self.scene.labels[a]}，再检查{self.scene.labels[b]}。")
            self.assertEqual(self.accept("第一个不用核对了。"), Task((b,), (), (a,)))
            self.assertEqual(self.accept("把刚才排除的那个再加回来。"), Task((b, a)))
