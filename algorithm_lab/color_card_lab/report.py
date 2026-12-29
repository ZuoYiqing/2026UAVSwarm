"""Render a standalone read-only report from a finished study_cards.py directory."""
from argparse import ArgumentParser
from hashlib import sha256
from html import escape
import json
from pathlib import Path


NAMES = {"A": "A · 断联暂停", "B": "B · 限额继续", "C72": "C · 历史更新"}
STRATA = {"blackout-sampled": "持续断开 · 辅助流抽样", "partition-sampled": "临时断开 · 辅助流抽样",
          "lossy-full": "丢包 · 满负载", "lossy-quiet": "丢包 · 无辅助流"}
COLORS = {"blue": "蓝", "green": "绿", "red": "红"}
OPERATIONS = {"wait": "等待", "work": "继续", "release": "申请释放"}


def load(root):
    plan = json.loads((root / "protocol.json").read_bytes())
    encoded = (root / "learn/training.json").read_bytes()
    book = json.loads(encoded)
    source = sha256(encoded).hexdigest()
    frozen = sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    old, new = [json.loads((root / group / "summary.json").read_bytes())
                for group in ("historical", "unseen")]
    if (any(obj["execution_authorized"] is not False for obj in (plan, book, old, new))
            or book["frozen_digest"] != frozen
            or any(report["training_sha256"] != source or report["protocol"] != frozen
                   for report in (old, new))
            or [r["config"] for r in new["rows"]] != plan["test"]
            or len(old["rows"]) != len(book["pair_ids"]) or not new["rows"]):
        raise ValueError("mixed_or_incomplete_card_study")
    extra = json.loads((root / "episode/protocol.json").read_bytes())
    more = json.loads((root / "episode/summary.json").read_bytes())
    if (any(d["execution_authorized"] is not False or d["post_hoc"] is not True
            for d in (extra, more)) or extra["training_sha256"] != source
            or extra["unseen"] != plan["test"]
            or extra["historical"] != [r["config"] for r in old["rows"]]
            or more["unseen"]["counts"]["units"] != new["totals"]["B"]["units"]):
        raise ValueError("mixed_or_incomplete_episode_study")
    return old, new, book, more


def table(headers, rows):
    def row(values, tag):
        return "<tr>" + "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values) + "</tr>"
    return ('<div class="scroll"><table><thead>' + row(headers, "th") +
            "</thead><tbody>" + "".join(row(values, "td") for values in rows) +
            "</tbody></table></div>")


def section(title, body, note=""):
    return "<section><h2>" + escape(title) + "</h2>" + body + "<p>" + escape(note) + "</p></section>"


def counts(report, arms):
    rows = []
    for arm, label in arms.items():
        x = report["totals"][arm]
        ops = x["choices"]
        rows.append([label, x["units"], x["local_finished"], x["by_deadline"], x["observed_by_deadline"],
                     x["verified"], x["offline_work"], ops.get("voluntary_release", 0)])
    return table(["策略", "单元", "本地完成", "按期且可证", "6 秒时已核验", "最终核验", "离线工作次数", "主动释放"], rows)


def time_ms(t):
    return "未记录" if t is None else f"{t / 1000:g} 秒"


def examples(rows):
    # Select examples only for explanation; these do not contribute new scores.
    seed18 = next(r for r in rows["old"] if r["config"]["profile"] == "lossy"
                  and r["config"]["seed"] == 18 and r["config"]["case_id"] == "handoff")
    selected = [("历史反例", seed18, "blue")]
    for label, direction in (("C 较晚或缺证", 1), ("C 较早或补证", -1)):
        choices = []
        for r in rows["new"]:
            for unit in COLORS:
                b, c = [r["arms"][k]["verified_ms"][unit] for k in ("B", "C72")]
                if b == c:
                    continue
                missing = b is None or c is None
                sign = 1 if c is None else -1 if b is None else (1 if c > b else -1)
                if sign == direction:
                    choices.append(((missing, 0 if missing else abs(c-b)), r, unit))
        if choices:
            _, example, color = max(choices, key=lambda x: x[0])
            selected.append((label, example, color))
    body = []
    for label, r, unit in selected:
        cfg = r["config"]
        condition = (f'#{r["index"]} · {cfg["profile"]}/{cfg["load"]}/{cfg["case_id"]} · '
                     f'种子 {cfg["seed"]} · {COLORS[unit]}卡')
        times = []
        for key in NAMES:
            a = r["arms"][key]
            times.append(time_ms(a["local_ms"][unit]) + " / " + time_ms(a["verified_ms"][unit]))
        body.append((label, condition, *times))
    return table(["出处", "条件 / 单元", "A 本地 / 核验", "B 本地 / 核验", "C 本地 / 核验"], body)

HEAD = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>断联时的色卡分拣 · 三策略对照</title>
<style>
*{box-sizing:border-box}body{background:#f1f4f3;color:#152e37;margin:0;
font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1270px;margin:auto;padding:3vw}header,section{border-radius:14px;padding:22px 26px}
header{background:#12343e;color:white}header p{color:#bde4dc}h1,h2,p{margin:0}
h1{font-size:clamp(22px,3.2vw,36px)}h2{font-size:19px}
section{background:white;margin-top:15px;border:1px solid #dce6e5;break-inside:avoid}
.scroll{overflow-x:auto;margin:12px 0}table{width:100%;border-collapse:collapse;white-space:nowrap}
td,th{padding:9px 12px;border-bottom:1px solid #e5edeb;text-align:right}
th{background:#eef5f3;color:#3f5e63;font-size:13px}td:first-child,th:first-child{text-align:left}
td:first-child{font-weight:600}tbody tr:last-child{color:#006756}section p,footer{font-size:14px;color:#4b6667}
footer{padding:20px 0;overflow-wrap:anywhere}footer code{font-size:12px}
@media(max-width:660px){header,section{padding:14px}td,th{padding:8px}}
</style><main>"""


def render(old, new, book, more):
    training = book["learning_rows"]
    groups = book["tables"]["72"]["groups"]
    samples = sum("probe_sha256" in item for item in training)
    title = f'历史 {len(old["rows"])} 对 · 留出 {len(new["rows"])} 组 · 纯合成，不接设备'
    results = new["totals"]
    cards = [HEAD, "<header><p>离线分拣实验　 / 　" + escape(title) +
             "</p><h1>断联时，继续、等待还是申请交接？</h1><p>比较相同输入、相同额度规则下的决策。"
             "地面的核验与改派不由本地模型决定。</p></header>"]
    cards.append(section("01　未参与更新的场景", counts(new, NAMES),
                         "每组蓝、绿、红各一单元。本地完成不代表地面已核验。按期且可证指 6 秒内本地完成，"
                         "并在 12 秒截止前核验；6 秒时已核验要求证据当时已齐。离线工作、释放为动作次数，不是成功数。"))
    cards.append(section("02　增加历史，留出成绩怎样变化？",
                         counts(new, {f"C{n}": f"已读 {n} 对" for n in (0, 24, 48, 72)}),
                         "C 从断联等候开始。每个检查点都在同一批留出场景测量；重复评分不增加独立样本数。"))
    strata = []
    for key, group in sorted(new["strata"].items()):
        row = [STRATA.get(key, key), group["A"]["units"]]
        for k in NAMES:
            a = group[k]
            row.append(f'{a["local_finished"]} / {a["by_deadline"]} / {a["verified"]}')
        strata.append(row)
    cards.append(section("03　留出场景按链路与负载拆分",
                         table(["条件", "每组单元", *NAMES.values()], strata),
                         "各列依次为本地完成 / 按期且可证 / 最终核验。相同种子固定丢包槽，不保证丢失同一条业务消息。"))
    changes = []
    for k in ("A", "B"):
        rec = new["compared_to"][k]
        def triple(field):
            return " / ".join(str(rec["paired_runs"].get(field+"_"+part, 0))
                              for part in ("more", "equal", "less"))
        changes.append([f"C 对 {k}", triple("by_deadline"), triple("verified"),
                        rec["both_verified"], rec["faster"], rec["slower"]])
    cards.append(section("04　与基线逐组比较",
                         table(["对照", "按期：多 / 平 / 少", "最终：多 / 平 / 少", "双方核验单元",
                                "C 核验更早", "C 核验更晚"], changes),
                         "前两组比较以场景为单位，耗时只比较双方都有核验时刻的同一单元；未核验不记成零秒。"))
    actions = []
    for k, name in NAMES.items():
        x = results[k]
        c = x["choices"]
        actions.append([name, c.get("available_wait", 0), c.get("empty_wait", 0),
                        c.get("mandatory_release", 0), c.get("voluntary_release", 0),
                        x["owner_changes"], x["accepted"], x["conflicts"], x["score_faults"]])
    cards.append(section("05　等待、释放、改派与接手",
                         table(["策略", "有额度等候", "零额度等候", "强制释放", "主动释放",
                                "地面改派", "接手确认", "冲突", "评分错误"], actions),
                         "本地不可用时必须释放；主动释放仅限第一代蓝卡持有者。释放不等于已改派，改派也不等于接手成功。"))
    context_rows = []
    for key, row in sorted(groups.items()):
        who, quota, stage = key.split("/")
        context_rows.append(["蓝卡首任" if who == "blue_A" else "其他",
                             "覆盖余量" if quota == "covered" else "不足以做完",
                             "≤ 3 张" if stage == "near" else "> 3 张", row["support"],
                             OPERATIONS[row["action"]]])
    cards.append(section("06　C 的断联选择依据",
                         table(["身份", "离线额度", "剩余工作", "可比记录", "有额度且就绪时"], context_rows),
                         f"从共同局部前缀提取 {len(training)} 条对照；主动释放另做 {samples} 次合成探针。"
                         "未见情境或样本不足 3 条时等待。主动释放须在最终核验上占优，或同分时在按期且可证上占优。"))
    cards.append(section("07　反例与个案复查", examples({"old": old["rows"], "new": new["rows"]}),
                         "首行保留历史种子 18 蓝卡交接反例。其余行在留出组内按 C 对 B 的核验差异选例，"
                         "优先一方缺证，其次取时差最大的例子。个案不作为新增成绩。"))
    followup = {"totals": {**results, "episode": more["unseen"]["counts"]}}
    cards.append(section("08　追加诊断：连续工作中途是否该改变选择？",
                         counts(followup, {"B": NAMES["B"], "C72": "C · 逐步重判",
                                           "episode": "C+ · 同段连续（追加）"}),
                         "C+ 使用同一张表。仅当持有人和任务不变、进度和额度连续时，延续上次的继续选择；"
                         "每步重新检查就绪、连接和额度。它复用了同一批场景，不是第二次盲测。"
                         "留出 #38 红卡：C+ 在 6/8 时用完额度，B 已在另一条消息时序下完成，不能把差异都归因于一次等待。"))
    cards.append(section("附　原始场景回放，不是留出测试", counts(old, NAMES),
                         "离线逻辑节点与合成链路的结果不能证明真实设备表现或普遍改善。学习的是历史情境表，不是神经网络。"))
    cards.append("<footer>冻结方案摘要 <code>" + escape(new["protocol"]) +
                 "</code><br>经验文件 SHA-256 <code>" + escape(new["training_sha256"]) +
                 "</code></footer></main></html>")
    return "\n".join(cards)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    html = render(*load(root))
    target = root / "色卡三策略.html"
    with target.open("x", encoding="utf-8", newline="\n") as output:
        output.write(html)
    print(target.name)


if __name__ == "__main__":
    main()
