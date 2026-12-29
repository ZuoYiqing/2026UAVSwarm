"""Stateless text-only draft updates; the caller owns confirmation and model I/O."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import re

from ._vendor_task_memory_v1 import Scene, Task

PROMPT_VERSION = "delta_clarify_v5"
OPS = ("append", "prioritize", "swap", "exclude", "reference", "restore", "only", "clarify")
SYSTEM = """你是清单编辑器。catalog 是可查字典，previous 是上版，仅输出本句要求的改动。
返回 JSON {"edits":[{"op":"操作名","ids":[目录数字编号]}]}。不要重抄清单，不要把目录当作已选内容。
append 新建或按顺序追加；prioritize 将一个已有目标提到最前；swap 两个目标对调，ids 为空；
exclude 不核对；reference 只作定位（程序同时排除）；restore 恢复先前明确排除的一项；
only 只保留指定目标，不要逐个排除其他项；clarify 追问，ids 为空，不和别的操作混用。
“第几个”按 previous.t 的次序查 ID，不是字典编号。r 是参照，x 是排除，only 为真时不能再追加。
每轮一个主要操作，可另有不同对象的定位或排除操作。范围不清、矛盾、指代不明或无目标时选 clarify。"""

# Examples are deliberately outside the evaluated catalog. No dialog labels in the prompt.
EXAMPLES = """
以下是另一座图书馆的例子（11期刊、12画册、13索引卡、14书架），不属于本次目录：
空清单，先清点画册，然后清点期刊：{"edits":[{"op":"append","ids":[12,11]}]}
上版 t=[12,11]，顺序倒过来：{"edits":[{"op":"swap","ids":[]}]}
上版 t=[12,11]，那本不算了：{"edits":[{"op":"clarify","ids":[]}]}
上版 t=[12,11]，第一项不用清点了：{"edits":[{"op":"exclude","ids":[12]}]}
空清单，书架仅用来认位置，这次只清点索引卡：{"edits":[{"op":"only","ids":[13]},{"op":"reference","ids":[14]}]}
示例结束。只处理用户给出的本轮请求。"""

CLARIFY_FIRST = """
先判断能否唯一执行编辑，再选操作。以下任一步不成立，唯一输出 {"edits":[{"op":"clarify","ids":[]}]}。
1. 对象必须有依据：明确名称或别名，或上版中唯一能解出的序号或指代。上版没有重要性评分、
历史对话或未列出的对象。不能从多个候选中猜一个，不能用相似名称代替目录外的对象。
2. 新增目标必须 can_target=true；定位不等于核对。上版 only 为真不能扩充。
3. 删除后必须还留有核对目标。无权自行解锁限制或猜用户想改成谁。
图书馆对照：上版 t=[12,11]，“只盘点后一本”可操作，输出 {"edits":[{"op":"only","ids":[11]}]}；
同一上版，“只盘点那一本”或“去掉价值较低的一本”都没有唯一依据，输出 {"edits":[{"op":"clarify","ids":[]}]}。
能唯一确定的正常请求仍要编辑，不能一律追问。只返回 JSON。"""


def output_schema() -> dict:
    action = {"type": "object", "additionalProperties": False, "required": ["op", "ids"],
              "properties": {"op": {"type": "string", "enum": list(OPS)},
                             "ids": {"type": "array", "items": {"type": "integer"}}}}
    return {"type": "object", "required": ["edits"], "additionalProperties": False,
            "properties": {"edits": {"type": "array", "minItems": 1, "maxItems": 3, "items": action}}}



@dataclass(frozen=True)
class ModelDecision:
    status: str
    candidate: Task | None
    reason_code: str
    question: str | None = None


def _check_inputs(scene: Scene, before: Task, objective: str):
    if (type(objective) is not str or not objective.strip() or len(objective) > 512
            or any(0xd800 <= ord(c) <= 0xdfff or c == "\0" for c in objective)):
        raise ValueError("INVALID_OBJECTIVE")
    if (not isinstance(before, Task) or type(before.only_listed_targets) is not bool
            or any(type(xs) is not tuple or any(type(x) is not str for x in xs)
                   for xs in (before.targets, before.reference_only, before.excluded_targets))
            or (before != Task() and scene.check(before))):
        raise ValueError("INVALID_CONFIRMED_STATE")


def build_messages(scene: Scene, before: Task, objective: str) -> list[dict]:
    """Use only the trusted catalog, accepted snapshot and this utterance."""
    _check_inputs(scene, before, objective)
    ids = {item: i for i, item in enumerate(scene.ids, 1)}
    catalog = [{"id": i, "label": scene.labels[item],
                "aliases": [name for name, items in scene.names.items()
                            if item in items and name != scene.labels[item]],
                "can_target": item in scene.allowed} for item, i in ids.items()]
    previous = {"t": [ids[t] for t in before.targets],
                "r": [ids[t] for t in before.reference_only],
                "x": [ids[t] for t in before.excluded_targets],
                "only": before.only_listed_targets}
    body = {"catalog": catalog, "previous": previous, "objective": objective}
    return [{"role": "system", "content": SYSTEM + EXAMPLES + CLARIFY_FIRST},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False, separators=(",", ":"))}]


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("DUPLICATE_KEY")
        obj[key] = value
    return obj


def _bad_number(_):
    raise ValueError("INVALID_NUMBER")


def _load(raw):
    if type(raw) is not str or not 1 <= len(raw) <= 4096:
        raise ValueError("INVALID_OUTPUT_SIZE")
    try:
        return json.loads(raw, object_pairs_hook=_unique,
                          parse_constant=_bad_number, parse_float=_bad_number,
                          parse_int=lambda x: int(x) if len(x) < 10 else _bad_number(x))
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("INVALID_JSON") from None


def _parse_ops(scene, raw):
    data = _load(raw)
    if not isinstance(data, dict) or set(data) != {"edits"}:
        raise ValueError("EXPECTED_EDITS_ONLY")
    edits = data["edits"]
    if type(edits) is not list or not 1 <= len(edits) <= 3:
        raise ValueError("EDIT_COUNT")
    result, touched = {}, set()
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"op", "ids"} or edit["op"] not in OPS:
            raise ValueError("UNKNOWN_EDIT")
        op, ids = edit["op"], edit["ids"]
        if type(ids) is not list or any(type(n) is not int or not 1 <= n <= len(scene.ids) for n in ids):
            raise ValueError("INVALID_INDICES")
        if op in {"swap", "clarify"}:
            if ids or len(edits) != 1:
                raise ValueError("STANDALONE_EDIT_REQUIRED")
        elif not ids or (op in {"prioritize", "restore"} and len(ids) != 1):
            raise ValueError("WRONG_EDIT_ARITY")
        if op in result or touched.intersection(ids) or len(set(ids)) != len(ids):
            raise ValueError("CONFLICTING_EDITS")
        touched.update(ids)
        result[op] = tuple(scene.ids[n - 1] for n in ids)
    if len(set(result) - {"reference", "exclude"}) > 1:
        raise ValueError("MULTIPLE_PRIMARY_EDITS")
    return result


def _apply(scene, before: Task, edits) -> Task:
    """Validate the whole patch against one snapshot. No mutation or implicit repair."""
    targets = before.targets
    excluded = before.excluded_targets
    refs = before.reference_only
    if "swap" in edits:
        if len(targets) != 2:
            raise ValueError("PAIR_REQUIRED")
        targets = targets[::-1]
    elif "prioritize" in edits:
        item, = edits["prioritize"]
        if item not in targets:
            raise ValueError("NOT_IN_PREVIOUS_TARGETS")
        targets = (item, *(t for t in targets if t != item))
    elif "append" in edits:
        if before.only_listed_targets:
            raise ValueError("RESTRICTION_STILL_ACTIVE")
        targets += edits["append"]
    elif "only" in edits:
        if targets and not set(edits["only"]) <= set(targets):
            raise ValueError("NOT_IN_PREVIOUS_TARGETS")
        targets = edits["only"]
    elif "restore" in edits:
        item, = edits["restore"]
        if item not in excluded or item in refs or before.only_listed_targets:
            raise ValueError("RESTORE_NOT_ALLOWED")
        targets += (item,)
        excluded = tuple(t for t in excluded if t != item)

    # A reference also excludes that item. Reject, never partially apply, on conflicts.
    as_refs = edits.get("reference", ())
    removed = as_refs + edits.get("exclude", ())
    targets = tuple(t for t in targets if t not in removed)
    refs += tuple(t for t in as_refs if t not in refs)
    excluded += tuple(t for t in removed if t not in excluded)
    candidate = replace(before, targets=targets, reference_only=refs, excluded_targets=excluded,
                        only_listed_targets=before.only_listed_targets or "only" in edits)
    if issue := scene.check(candidate):
        raise ValueError(issue)
    return candidate


# Negative/positional cues belong to a clause, not to the whole task. Unknown
# language should lose coverage, not make a proposed edit authoritative.
_NUMBER = "一二三四五六七八九"
_ORDINAL = rf"第([{_NUMBER}]|[0-9]+)(?:个|项|处)|(?:末尾|最后)(?:的|那)?一?[项个处]"
_PRONOUN = r"(?:那|这)(?:一)?(?:个|项|处)(?:目标)?"
_REFERENCE = r"定位|参照|参考|地标|认位置"
_NEGATIVE = r"(?:不用|不必|无需|不要|不再|别再?|不)(?:再)?(?:核对|检查|巡检|查|看)|排除|删除|去掉|移除|删掉|剔除"
_ONLY = r"(?:只|仅)(?:要|需|需要)?(?:核对|保留|查|看|巡检|检查|留下|关注)|只要"
_PRIORITY = r"优先|放在?(?:最)?(?:开头|前面|前边|前头|第一)|提到(?:最)?前|排(?:在)?(?:最)?前|挪到(?:最)?前面"
_RESTORE = r"加回|还原|恢复"
_SWAP = r"对调|互换|交换|反过来|倒过来|颠倒|调换|反转"
_APPEND = r"巡检|检查|核对|复核|巡看|查一下|看一下|看一眼|查看|看看|加上|加进|加入|加一下|追加|增加|添加|补上|列为目标|列入|接在最后"
# Reject unknown fragments, e.g. a second unknown entity or a compound name
# containing a real alias. Catalog names themselves are not operation cues.
_CONTEXT = re.compile(
    rf"{_NEGATIVE}|{_ONLY}|{_PRIORITY}|{_RESTORE}|{_APPEND}|{_REFERENCE}|"
    r"请|帮我|给我|麻烦|先|再|然后|接着|最后|顺便|顺路|现在|这一轮|本轮|这次|把|将|"
    r"只用来|只用于|仅用来|仅用于|只拿来|只作为|仅作为|改作|当作|作为|当|继续|仍然|"
    r"也|和|以及|还有|与|及|、|并且|并|之前|之后|保留|回来|来|一下|了|吧|的|\s")


def _resolve(scene, before, text):
    """Longest non-overlapping catalog names; ordinals always index previous.t."""
    names = "|".join(map(re.escape, sorted(scene.names, key=len, reverse=True)))
    pattern = rf"(?:{names})|{_ORDINAL}|{_PRONOUN}"
    mentions = []
    residue = re.sub(pattern, "", text)
    if _CONTEXT.sub("", residue):
        raise ValueError("UNRESOLVED_CLAUSE")
    for match in re.finditer(pattern, text):
        word = match[0]
        if word in scene.names:
            choices = scene.names[word]
            if len(choices) != 1:
                raise ValueError("TARGET_AMBIGUOUS")
            item, = choices
        elif re.fullmatch(_PRONOUN, word):
            if len(before.targets) != 1:
                raise ValueError("REFERENT_UNCLEAR")
            item, = before.targets
        else:
            number = match[1]
            if not number:
                n = len(before.targets)
            elif number.isascii():
                n = int(number)
            else:
                n = _NUMBER.index(number) + 1
            if not 1 <= n <= len(before.targets):
                raise ValueError("MISSING_ORDINAL")
            item = before.targets[n-1]
        mentions.append(item)
    return tuple(mentions), residue


def _verify_semantics(scene, before, text, edits, candidate):
    """Only veto; never substitute a rule answer, silently discard edits or rewrite ids."""
    if re.search(r"不太重要|不重要|最重要|次要|最紧急|优先级最[高低]|价值最[高低]", text):
        raise ValueError("RANKING_MISSING")
    if re.search(r"(上次|之前|刚才|前面)说的|别的地方|另一个|剩下的?那个", text):
        raise ValueError("HISTORY_MISSING")
    if re.search(r"不(?:要|用|必)?(?:再)?(?:对调|交换|调换|互换|优先|恢复|追加|加|删除|排除|参照|定位|作为)|"
                 r"别(?:把|将|删|加|调|换|改|恢复)|取消|解除|暂缓|无需再?加|不要只|不仅|不只|不排除|不用不", text):
        raise ValueError("UNRESOLVED_RESTRICTION")
    if "swap" in edits:
        if not re.fullmatch(r"(?:请|本轮|现在|把|将|两个|这两项|这两个|目标|位置|顺序|的|一下|排|对调|互换|"
                            r"交换|反过来|倒过来|颠倒|调换|反转|[\s，,。！!])+", text) or not re.search(_SWAP, text):
            raise ValueError("SWAP_NOT_GROUNDED")
        return
    if re.search(_SWAP, text):
        raise ValueError("MISSING_SWAP")
    if "restore" in edits and re.search(_RESTORE, text):
        names = [name for name in scene.names if name in text]
        if not names and re.fullmatch(r"(?:请)?(?:把)?(?:刚才|之前)?(?:排除|移除|剔除)的那(?:个|一项)(?:再)?"
                                      r"(?:加回(?:来)?|还原|恢复)[。！! ]*", text):
            eligible = set(before.excluded_targets) - set(before.reference_only)
            if len(eligible) != 1 or edits != {"restore": tuple(eligible)}:
                raise ValueError("RESTORE_UNCLEAR")
            return

    evidence = {}
    keep = set()
    was_ref = False
    for clause in re.split(r"[,，。；;！!\n]", text):
        clause = clause.strip()
        if not clause or clause in {"对", "不对", "请", "本轮", "范围不动", "明确一下", "其他不变"}:
            continue
        if was_ref and re.fullmatch(r"(?:不用核对|不查它|核对名单里去掉它|别列成核对对象)", clause):
            continue
        items, cue = _resolve(scene, before, clause)
        if not items:
            raise ValueError("UNRESOLVED_CLAUSE")
        # Do not spread negative or reference polarity across two different subjects.
        negative = re.search(_NEGATIVE, cue)
        reference = re.search(_REFERENCE, cue)
        if len(items) > 1 and (negative or reference):
            raise ValueError("AMBIGUOUS_ROLE_SCOPE")
        if sum(bool(re.search(pattern, cue)) for pattern in
               (_NEGATIVE, _REFERENCE, _ONLY, _PRIORITY, _RESTORE)) > 1:
            raise ValueError("CONFLICTING_CUES")
        was_ref = bool(reference)
        if re.search(_RESTORE, cue):
            op = "restore"
        elif reference:
            op = "reference"
        elif negative:
            op = "exclude"
        elif re.search(r"不|别|无需|取消|勿|禁止|除外", cue):
            raise ValueError("UNRESOLVED_RESTRICTION")
        elif re.search(_ONLY, cue):
            op = "only"
        elif re.search(_PRIORITY, cue):
            op = "prioritize"
        elif re.search(_APPEND, cue):
            op = "append"
        elif "保留" in cue:
            keep.update(items)
            continue
        else:
            raise ValueError("UNRESOLVED_CLAUSE")
        evidence[op] = evidence.get(op, ()) + items

    # Reversed temporal clauses must follow requested order, not first mention.
    if "之前" in text or "以前" in text:
        intent = scene.rules.recognize(text)
        if intent.status != "bound" or intent.mission_type != "inspection_snapshot" or "append" not in evidence:
            raise ValueError("UNRESOLVED_ORDER")
        evidence["append"] = tuple(b.entity_id for b in intent.parameters.targets)
    if not keep <= set(candidate.targets) or not keep <= set(before.targets):
        raise ValueError("PRESERVED_TARGET_MISSING")
    # Reaffirming an unchanged 'only' scope need not repeat a no-op edit.
    # This exception never adds a restriction or alters the model's patch.
    if ("only" not in edits and before.only_listed_targets
            and evidence.get("only") == before.targets == candidate.targets):
        del evidence["only"]
    if evidence != edits:
        raise ValueError("EDIT_EVIDENCE_MISMATCH")


def parse_reply(scene: Scene, before: Task, objective: str, raw: str) -> ModelDecision:
    """Validate one complete assistant content string. Never update the caller's draft."""
    try:
        _check_inputs(scene, before, objective)
        edits = _parse_ops(scene, raw)
        if "clarify" in edits:
            return ModelDecision("clarify", None, "MODEL_CLARIFY",
                                 "请明确要调整的对象、顺序和范围？")
        candidate = _apply(scene, before, edits)
        _verify_semantics(scene, before, objective.strip(), edits, candidate)
        return ModelDecision("proposed", candidate, "MODEL_PROPOSED")
    except ValueError as error:
        return ModelDecision("rejected", None, str(error), "无法确认本轮改动，请明确目标、顺序和限制。")
