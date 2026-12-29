"""Static, offline comparison of the paper-card pre-confirmation experiment only."""
from argparse import ArgumentParser
import json
from pathlib import Path

if __package__:
    from .memory_report import COUNTS, HEAD, STAGES, conditions, decision_counts, table, txt
else:
    from memory_report import COUNTS, HEAD, STAGES, conditions, decision_counts, table, txt


ARMS = {"A": "A · 断联暂停", "B": "B · 限额继续", "Cplus": "C+ · 上一版",
        "memory": "直接释放", "traffic": "只通信不采纳", "gate": "先确认再释放"}
EXPLORATORY = {"combined": "确认 + C+ 背景"}
LABELS = {**ARMS, **EXPLORATORY}
FRESH = {"fresh_native": "新条件 · 丢包槽", "fresh_extended": "新条件 · 回单忽略窗口"}
REPEAT = {"previous_native": "复测 · 原丢包条件", "previous_extended": "复测 · 原回单条件"}
SIGNALS = ("offered", "asked", "ready", "confirmed", "delivered", "consumed")
TRAFFIC = ("note_count", "note_bytes", "offered_bytes")


def checked(path):
    doc = json.loads(path.read_bytes())
    if doc["execution_authorized"] is not False or set(doc["families"]) != set(FRESH) | set(REPEAT):
        raise ValueError("expected_four_offline_families")
    digest = doc["protocol_sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid_protocol_digest")
    for group in doc["families"].values():
        rows = group["rows"]
        if len(rows) != 72 or {r["index"] for r in rows} != set(range(1, 73)):
            raise ValueError("incomplete_family")
        if len({json.dumps(r["config"], sort_keys=True) for r in rows}) != 72:
            raise ValueError("repeated_config_in_family")
        for row in rows:
            if set(row["arms"]) != set(LABELS):
                raise ValueError("missing_arm")
            for arm in row["arms"].values():
                t = arm["transfer"]
                if (any(type(arm[f]) is not bool for f in SIGNALS)
                        or any(type(arm[f]) is not int or arm[f] < 0 for f in COUNTS + TRAFFIC)
                        or t["kind"] not in ("voluntary", "mandatory", "none")
                        or any(type(t[f]) is not bool for f in STAGES)):
                    raise ValueError("invalid_record")
        for k in LABELS:
            totals = group["totals"][k]
            for f in COUNTS + TRAFFIC:
                if f in TRAFFIC and f not in totals:
                    continue
                if totals[f] != sum(r["arms"][k][f] for r in rows):
                    raise ValueError(f"total_mismatch:{k}/{f}")
    return doc


def passed(group):
    b, g = (group["totals"][k] for k in ("B", "gate"))
    return (g["by_deadline"] > b["by_deadline"] and g["verified"] >= b["verified"]
            and g["conflicts"] == g["score_faults"] == 0)


def verdict(group):
    return ('<b class="pass">达到标准</b>' if passed(group)
            else '<b class="miss">未达标准</b>')


def outcomes(group, labels):
    totals = group["totals"]
    return table(["策略", "本地完成", "按期且可证", "6 秒时已核验", "最终核验",
                  "离线工作", "冲突", "评分错误"],
                 [(name, *(totals[k][f] for f in ("local_finished", "by_deadline",
                   "observed_by_deadline", "verified", "offline_work", "conflicts", "score_faults")))
                  for k, name in labels.items()])


def paired(group):
    lines = []
    for key in ("B", "memory", "traffic"):
        values = [ARMS[key]]
        for field in ("by_deadline", "verified"):
            ds = [r["arms"]["gate"][field] - r["arms"][key][field] for r in group["rows"]]
            values += [f"{sum(ds):+}", f"{sum(x>0 for x in ds)} / {ds.count(0)} / {sum(x<0 for x in ds)}"]
        lines.append(values)
    return table(["先确认减去", "按期差", "按期：多 / 平 / 少", "核验差", "核验：多 / 平 / 少"], lines)


def signals(rows):
    lines = []
    for arm in ("traffic", "gate", "combined"):
        records = [r["arms"][arm] for r in rows]
        counts = [sum(x[k] for x in records) for k in SIGNALS]
        lines.append([LABELS[arm], *counts, sum(x["delivered"] and not x["consumed"] for x in records)])
    return table(["策略", "发意向", "发询问", "发就绪", "发确认", "原工位收到", "采纳并释放",
                  "收到未采纳"], lines)


def volumes(rows):
    lines = []
    base = sum(r["arms"]["B"]["offered_bytes"] for r in rows)
    for key, name in LABELS.items():
        records = [r["arms"][key] for r in rows]
        notes, size, offered = [sum(x[field] for x in records) for field in TRAFFIC]
        lines.append([name, f"{notes:,}", f"{size:,}", f"{offered:,}", f"{offered-base:+,}"])
    return table(["策略", "确认链消息数", "确认链字节", "全链路字节", "全链路相对 B"], lines)


def examples(rows):
    def diff(row, metric):
        arms = row["arms"]
        return arms["gate"][metric] - arms["B"][metric]

    def rank(row):
        return diff(row, "verified"), diff(row, "by_deadline"), row["index"]

    def pair(arm):
        return f'{arm["by_deadline"]} / {arm["verified"]}'

    def milestone(arm):
        transfer = arm["transfer"]
        if transfer["kind"] == "voluntary":
            status = ("已释放", "有提议", "已改派", "已接手", "接手后推进", "已核验", "按期且可证")
            return status[max([0] + [i for i, s in enumerate(STAGES, 1) if transfer[s]])]
        if transfer["kind"] == "mandatory":
            return "强制释放"
        return "收到未采纳" if arm["delivered"] else "未主动释放"

    results = []
    for label, candidates, ordering in [
        ("交接且按期", [r for r in rows if r["arms"]["gate"]["transfer"]["kind"] == "voluntary"
                    and r["arms"]["gate"]["transfer"]["by_deadline"]], lambda r: r["index"]),
        ("按期或核验少于 B", [r for r in rows if min(rank(r)[:2]) < 0], rank),
        ("收到但未释放", [r for r in rows if r["arms"]["gate"]["delivered"]
                      and not r["arms"]["gate"]["consumed"]], lambda r: r["index"]),
    ]:
        if not candidates:
            results.append([label, "无此案例", "—", "—", "—", "—", "—"])
            continue
        row = min(candidates, key=ordering)
        arms = row["arms"]
        results.append([label, f'#{row["index"]} · {conditions(row["config"])}',
                        milestone(arms["gate"]), *(pair(arms[k]) for k in ("gate", "B", "traffic", "memory"))])
    return table(["样例", "组内编号与条件", "主策略蓝卡", "先确认", "B", "只通信", "直接释放"], results)


def family_report(key, group):
    rows = group["rows"]
    title = (FRESH | REPEAT)[key]
    summary = verdict(group) if key in FRESH else "不计主判定"
    return "".join([
        "<section><h2>", txt(title), "　", summary, "</h2>",
        '<div class="primary">', outcomes(group, ARMS), "</div>",
        "<h3>同条件下，先确认比其他策略多完成多少？</h3>", paired(group),
        "<p>差值按色卡单元计算，多 / 平 / 少按 72 组计算。只通信组同样询问并等待回应，"
        "但不据此交接；它用来区分发消息、等待与采纳交接的影响，不能保证实际字节数一致。</p>",
        "<h3>确认发出后，是否真的发生交接？</h3>", signals(rows),
        "<p>每列统计发生过相应事件的组数。收到确认时它可能已经过期，不能把送达记作释放、更不能记作接手。</p>",
        table(["策略", "主动释放", "提议", "地面改派", "接手", "接手后推进",
               "最终核验", "按期且可证", "另计强制释放"],
              [[name, *decision_counts(rows, k)] for k, name in LABELS.items()]),
        "<p>中间阶段只计主动释放的蓝卡，强制释放另计。没有核验证据不等于本地没有完成。</p>",
        "<h3>额外通信</h3>", volumes(rows),
        "<p>确认链字节是新增消息本身。全链路字节是本组模拟上下行发送量，不是送达量。"
        "全链路相对 B 的变化还含其他消息增减，不能直接当作确认链开销。</p>",
        "<h3>逐组核对 · 全组按期 / 最终核验</h3>", examples(rows),
        "<p>每组 3 个单元。交接按期和收到未释放各取首例；反例先取最终核验损失最大，"
        "再取按期损失最大，仍相同取最小编号。可重复选中同一组。单张卡成功不代表全组受益。</p>",
        "<details><summary>探索对照 · 先确认叠加 C+ 背景，不参与主判定</summary>",
        outcomes(group, EXPLORATORY), "</details></section>"])


def diagnosis(root, doc):
    """Only show the supplementary attribution beside the exact recorded experiment."""
    from hashlib import sha256
    hashes = json.loads(Path(__file__).with_name("confirm_reference.json").read_bytes())["files"]
    for name, h in hashes.items():
        if sha256((root/name).read_bytes()).hexdigest() != h:
            raise ValueError("different_diagnostic_files")
    diag = json.loads((root/"diagnostic/findings.json").read_bytes())
    r = next(r for r in diag["rows"] if r["index"] == 24)
    if r["trials"]["gate"] != doc["families"]["fresh_native"]["rows"][23]["arms"]["gate"]:
        raise ValueError("different_case")
    data = []
    for key, label in [("B", "B"), ("NotesOnly", "只问不等"), ("WaitOnly", "只等不问"),
                       ("gate", "先确认")]:
        s = r["trials"][key]
        t = s["verified_ms"]
        data.append([label, s["by_deadline"], s["verified"], s["note_count"],
                     t["blue"] or "未核验", t["red"] or "未核验"])
    return ("<section><h2>达标不等于两组都靠交接获益</h2>"
            "<p>新丢包组仅第 24 组多一项，整组没有主动交接。事后对全部 6 组发起询问的案例拆分等待与通信："
            "下面是第 24 组，单独等待也能复现红卡收益。共享队列和丢包槽会受其他工位动作影响。"
            "这不是独立新测试，旧丢包条件下也没有净提升。</p>"
            + table(["第 24 组", "按期", "核验", "询问链消息", "蓝卡核验 ms", "红卡核验 ms"], data)
            + "<p>新回单缺失组中，先确认和直接释放都是 206 项按期、210 项最终核验。"
            "主动释放从 36 次减为 16 次，但第 6 秒地面已核验从 206 项降为 198 项。"
            "区别在于减少了放手次数，并非进一步提高了完成数。</p></section>")


def render(doc, extra=""):
    groups = doc["families"]
    result = "两个新条件组均达标" if all(passed(groups[k]) for k in FRESH) else "两个新条件组未同时达标"
    parts = [HEAD.replace("经验与交接", "先确认再交接"),
             "<header><p>离线色卡分拣　/　交接前确认</p><h1>确认对方就绪，再释放会更好吗？</h1>",
             "<p>", result, "。以先确认再释放为主策略，分别与 B 比较：按期且可证严格更多，"
             "最终核验不减少，主策略冲突和评分错误均为零。两组必须各自通过，不能相互抵消。</p></header>",
             '<div class="grid">']
    for k, name in FRESH.items():
        group = groups[k]
        b, g = (group["totals"][arm] for arm in ("B", "gate"))
        parts.append(f'<section>{txt(name)} · 先确认相对 B'
                     f'<strong>按期 {g["by_deadline"]-b["by_deadline"]:+}　'
                     f'核验 {g["verified"]-b["verified"]:+}</strong>{verdict(group)}</section>')
    parts.append('</div><section><h2>这轮换了什么？</h2>'
                 '<p>可用的 41 套牌已经用尽。这轮变化的是丢包槽的随机种子和模拟回单忽略时段，'
                 '不是全新牌组。相同种子不保证丢失同一条业务消息；旧条件复测不是独立证据。</p>'
                 '<p>每种策略每组条件共 72 局、216 个单元。按期且可证要求本地在 6 秒内完成、'
                 '地面在 12 秒内核验。“6 秒时已核验”只统计截止时地面已有的证据。离线工作按步计。'
                 '结果只描述这组离线合成分拣，不证明真实平台能力，也不能据此认定经验越多表现越好。</p></section>')
    parts.append(extra)
    parts.extend(family_report(k, groups[k]) for k in FRESH)
    parts.append("<details><summary>展开两个旧条件组的复测 · 不计主判定</summary>")
    parts.extend(family_report(k, groups[k]) for k in REPEAT)
    parts.append('</details><footer>协议 SHA-256（汇总文件所载，非独立鉴真）<br><code>'
                 + txt(doc["protocol_sha256"]) + '</code></footer></main></body></html>')
    return "\n".join(parts)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--diagnosis", action="store_true")
    args = parser.parse_args()
    root = args.root
    doc = checked(root / "summary.json")
    html = render(doc, diagnosis(root, doc) if args.diagnosis else "")
    target = root / ("先确认再交接-含诊断.html" if args.diagnosis else "先确认再交接.html")
    with target.open("x", encoding="utf-8", newline="\n") as output:
        output.write(html)
    print(target.name)


if __name__ == "__main__":
    main()
