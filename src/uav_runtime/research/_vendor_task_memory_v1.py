"""Session-local, proposal-only task memory. No execution or model dependency."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace

from uav_runtime.agent._vendor_intent_recognizer_v0 import CatalogEntry, RuleIntentRecognizer


@dataclass(frozen=True)
class Task:
    targets: tuple[str, ...] = ()
    reference_only: tuple[str, ...] = ()
    excluded_targets: tuple[str, ...] = ()
    only_listed_targets: bool = False

    def as_dict(self):
        return {"targets": list(self.targets), "reference_only": list(self.reference_only),
                "excluded_targets": list(self.excluded_targets),
                "only_listed_targets": self.only_listed_targets}


@dataclass(frozen=True)
class Preview:
    objective: str
    base_revision: int
    candidate: Task | None
    reason_code: str
    question: str | None = None


class Scene:
    def __init__(self, data):
        self.identity = {key: data[key] for key in ("scene_id", "map_version", "catalog_id")}
        if any(not isinstance(v, str) or not v.strip() for v in self.identity.values()):
            raise ValueError("MISSING_CATALOG_IDENTITY")
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
        self.fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        entries = tuple(CatalogEntry(**item) for item in data["catalog"])
        self.rules = RuleIntentRecognizer(entries)
        self.labels = {e.entity_id: e.label for e in entries}
        self.ids = tuple(self.labels)
        self.allowed = frozenset(data["preview_only_entity_ids"])
        refs = frozenset(data["reference_only_entity_ids"])
        if self.allowed & refs or self.allowed | refs != set(self.ids):
            raise ValueError("CATALOG_ROLE_MISMATCH")
        self.groups = {e.entity_id: e.exclusive_group for e in entries if e.exclusive_group}
        self.names = {}
        for entry in entries:
            for name in (entry.label, *entry.aliases):
                self.names.setdefault(name, set()).add(entry.entity_id)

    def check(self, task):
        for group in (task.targets, task.reference_only, task.excluded_targets):
            if len(group) != len(set(group)) or not set(group) <= self.labels.keys():
                return "INVALID_OR_REPEATED_ENTITY"
        if not task.targets:
            return "NO_TARGET_LEFT"
        if not set(task.targets) <= self.allowed:
            return "TARGET_REFERENCE_ONLY"
        if set(task.targets) & (set(task.reference_only) | set(task.excluded_targets)):
            return "TARGET_ROLE_CONFLICT"
        groups = [self.groups[t] for t in task.targets if t in self.groups]
        if len(groups) != len(set(groups)):
            return "CONFLICTING_TARGETS"
        return None


def _include(items, item):
    return items if item in items else (*items, item)


class TaskMemory:
    """One instance per task and scene. Only the last preview can be adopted."""

    def __init__(self, scene: Scene):
        self.scene = scene
        self._confirmed = Task()
        self._revision = 0
        self._pending = None

    @property
    def confirmed(self):
        return self._confirmed

    @property
    def revision(self):
        return self._revision

    def confirm(self, proposal: Preview, *, current_scene: Scene):
        if current_scene.fingerprint != self.scene.fingerprint:
            self._pending = None
            raise ValueError("SCENE_CHANGED")
        if proposal is not self._pending or proposal is None or proposal.base_revision != self.revision:
            raise ValueError("STALE_OR_FOREIGN_PREVIEW")
        if proposal.candidate is None:
            raise ValueError("CLARIFICATION_REQUIRED")
        self._confirmed = proposal.candidate
        self._revision += 1
        self._pending = None

    def preview(self, objective: str) -> Preview:
        self._pending = None
        task, code, question = self._interpret(objective)
        if task is not None and (problem := self.scene.check(task)):
            task, code = None, problem
            question = {"NO_TARGET_LEFT": "没有剩余目标。要取消任务，还是另选目标？",
                        "TARGET_REFERENCE_ONLY": "这个对象只能定位。要核对哪个可选目标？"
                        }.get(problem, "目标与当前限制冲突，请明确保留和排除项。")
        self._pending = Preview(objective, self.revision, task, code, question)
        return self._pending

    def _interpret(self, objective):
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 512:
            return None, "INVALID_OBJECTIVE", "请给出简短的任务或变更。"
        current = self.confirmed
        targets = current.targets
        if not targets:
            result = self.scene.rules.recognize(objective)
            if result.status == "bound" and result.mission_type == "inspection_snapshot":
                p = result.parameters
                return Task(tuple(b.entity_id for b in p.targets),
                            tuple(b.entity_id for b in p.reference_only),
                            tuple(b.entity_id for b in p.excluded_targets),
                            p.only_listed_targets), "INITIAL_SCOPE", None
            return None, "INITIAL_SCOPE_REQUIRED", result.clarification or "请先明确要核对的目标。"

        text = objective.strip().removesuffix("。").strip()
        text = re.sub(r"^(?:不对[，,]|现在|这次|本轮|请)", "", text)
        ambiguous = (None, "REFERENCE_UNRESOLVED", "具体指哪个对象？请说出目录名称或明确序号。")

        def resolve(name):
            if name in {"那个", "这个", "这个目标"}:
                return targets[0] if len(targets) == 1 else None
            if name in {"第一个", "第二个", "第三个", "第四个"}:
                index = "一二三四".index(name[1])
                return targets[index] if index < len(targets) else None
            matches = self.scene.names.get(name, ())
            return next(iter(matches)) if len(matches) == 1 else None

        if text in {"顺序对调", "两个位置反过来排", "把两个目标换个顺序"}:
            if len(targets) != 2:
                return None, "PAIR_REQUIRED", "请明确需要交换顺序的两个目标。"
            return replace(current, targets=targets[::-1]), "SWAP_PAIR", None
        if m := re.fullmatch(r"(.+?)优先(?:[，,](.+?)也保留)?", text):
            first = resolve(m[1])
            if first not in targets:
                return ambiguous
            if m[2] and resolve(m[2]) not in set(targets) - {first}:
                return ambiguous
            order = (first, *(t for t in targets if t != first))
            return replace(current, targets=order), "PRIORITIZE", None
        if m := re.fullmatch(r"只(?:核对|保留)(.+)", text):
            keep = resolve(m[1])
            if keep not in targets:
                return ambiguous
            return replace(current, targets=(keep,), only_listed_targets=True), "KEEP_ONLY", None

        if m := re.fullmatch(r"(.+?)(?:这次)?(只用来定位(?:[，,]不用核对)?|不用核对了?)", text):
            item = resolve(m[1])
            as_ref = m[2].startswith("只")
            if not item:
                return ambiguous
            refs = _include(current.reference_only, item) if as_ref else current.reference_only
            return replace(current, targets=tuple(t for t in targets if t != item),
                           excluded_targets=_include(current.excluded_targets, item),
                           reference_only=refs), "REFERENCE_ONLY" if as_ref else "EXCLUDE", None

        if text == "把刚才排除的那个再加回来":
            if len(current.excluded_targets) != 1:
                return ambiguous
            item = current.excluded_targets[0]
            if current.only_listed_targets or item in current.reference_only:
                return None, "RESTRICTION_STILL_ACTIVE", "是否解除仅作参照或限定范围的要求？"
            return replace(current, targets=(*targets, item), excluded_targets=()), "RESTORE", None
        if m := re.fullmatch(r"(?:再加上|加一下|追加)(.+)", text):
            item = resolve(m[1])
            if not item:
                return ambiguous
            if current.only_listed_targets or item in current.excluded_targets:
                return None, "RESTRICTION_STILL_ACTIVE", "新目标受之前的限制，是否明确解除限制？"
            return replace(current, targets=_include(targets, item)), "APPEND", None
        return None, "EDIT_UNRESOLVED", "请明确要保留、追加、排除或调整顺序的对象。"
