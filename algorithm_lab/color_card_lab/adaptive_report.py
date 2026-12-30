"""Render the recorded V4 synthetic sorting study; never run a policy or rescore a trace."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from pathlib import Path

if __package__:
    from .confirm_report import SIGNALS, TRAFFIC, outcomes
    from .memory_report import COUNTS, HEAD, STAGES, conditions, decision_counts, table, txt
else:
    from confirm_report import SIGNALS, TRAFFIC, outcomes
    from memory_report import COUNTS, HEAD, STAGES, conditions, decision_counts, table, txt


FAMILIES = {"native": "随机丢包", "extended": "回单缺失"}
ARMS = {"A": "A · 断联暂停", "B": "B · 限额继续", "Cplus": "C+ · 旧策略",
        "memory": "直接释放", "gate": "V3 · 固定预确认", "wait_only": "仅等待",
        "inquiry": "询问但不采纳", "adaptive": "V4 · 自适应"}
SELECTORS = ("wait_only", "inquiry", "adaptive")
UNITS = {"blue": "蓝", "green": "绿", "red": "红"}
CHOICES = {"work": "继续", **{f"{s}{i}": f"{label} {i} 拍"
                            for s, label in (("wait", "等待"), ("offer", "询问"))
                            for i in range(1, 5)}}


def difference(row, key="B", field="by_deadline"):
    arms = row["arms"]
    return arms["adaptive"][field] - arms[key][field]


def metrics(rows):
    return (sum(difference(r) for r in rows),
            sum(difference(r, field="verified") for r in rows),
            sum(r["arms"]["adaptive"]["conflicts"] for r in rows),
            sum(r["arms"]["adaptive"]["score_faults"] for r in rows))


def meets(m):
    by, verified, conflicts, errors = m
    return by > 0 and verified >= 0 and conflicts == errors == 0


def checked(path):
    doc = json.loads(path.read_bytes())
    if doc["execution_authorized"] is not False or set(doc["families"]) != set(FAMILIES):
        raise ValueError("expected_two_offline_families")
    for field in ("protocol_sha256", "training_sha256"):
        digest = doc[field]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("invalid_digest")
    for family in doc["families"].values():
        rows, blocks = family["rows"], family["blocks"]
        if (type(family["stable"]) is not bool or not rows
                or len({r["index"] for r in rows}) != len(rows)
                or len(blocks) != 4 or {b["block"] for b in blocks} != {1, 2, 3, 4}):
            raise ValueError("invalid_family")
        for row in rows:
            if set(row["arms"]) != set(ARMS):
                raise ValueError("missing_arm")
            for arm in row["arms"].values():
                t = arm["transfer"]
                if (any(type(arm[f]) is not bool for f in SIGNALS)
                        or any(type(arm[f]) is not int or arm[f] < 0 for f in COUNTS + TRAFFIC)
                        or t["kind"] not in ("voluntary", "mandatory", "none")
                        or any(type(t[f]) is not bool for f in STAGES)):
                    raise ValueError("invalid_record")
                for item in arm["selector"]:
                    if (item["choice"] not in CHOICES or item["unit"] not in UNITS
                            or not isinstance(item["key"], str)
                            or any(type(item[f]) is not int or item[f] < 0 for f in ("waited", "support"))):
                        raise ValueError("invalid_selector")
        for b in blocks:
            subset = [r for r in rows if r["block"] == b["block"]]
            m = metrics(subset)
            if (len(subset) != b["n"] or len(subset) * 4 != len(rows)
                    or m[:2] != (b["by_delta"], b["verified_delta"]) or meets(m) is not b["passed"]):
                raise ValueError("block_mismatch")
        for key in ARMS:
            totals = family["totals"][key]
            for field in COUNTS + TRAFFIC:
                if field in TRAFFIC and field not in totals:
                    continue
                if totals[field] != sum(r["arms"][key][field] for r in rows):
                    raise ValueError(f"total_mismatch:{key}/{field}")
    return doc


def batch_table(group):
    lines = []
    for b in sorted(group["blocks"], key=lambda b: b["block"]):
        rows = [r for r in group["rows"] if r["block"] == b["block"]]
        by, verified, conflicts, errors = metrics(rows)
        lines.append([b["block"], len(rows), f"{by:+}", f"{verified:+}", conflicts, errors,
                      "通过" if b["passed"] else "未过"])
    return table(["批次", "局数", "按期差", "核验差", "冲突", "评分错误", "相对 B"], lines)


def sensitivity(group):
    rows = group["rows"]
    totals = metrics(rows)
    singles = []
    clusters = defaultdict(list)
    for r in rows:
        if not meets(tuple(a - b for a, b in zip(totals, metrics([r])))):
            singles.append(r["index"])
        clusters[r["config"]["seed"]].append(r)
    results = []
    for seed, subset in sorted(clusters.items()):
        m = tuple(a - b for a, b in zip(totals, metrics(subset)))
        results.append([seed, len(subset), m[0], m[1], meets(m)])
    passed = all(d[4] for d in results)
    if (passed is not group["leave_one"]["passed"]
            or (passed and all(b["passed"] for b in group["blocks"])) is not group["stable"]):
        raise ValueError("inconsistent_stability")
    summary = ("去掉任意一局，合计仍达标。" if not singles else
               f"有 {len(singles)} 个关键单局，单独剔除其中任一局合计就不达标（首例 #{min(singles)}）。")
    if not meets(totals):
        summary = "合计本就未达标，不能宣称存在稳定优势。"
    failures = [str(r[0]) for r in results if not r[4]]
    note = (f"逐个去掉 {len(clusters)} 个种子簇，最小按期差 {min(r[2] for r in results):+}，"
            f"最小核验差 {min(r[3] for r in results):+}。两项最小值未必来自同一簇。"
            + ("剔除后不达标的种子：" + "、".join(failures) + "。" if failures else "每次剔除均通过。"))
    return ("<p>" + txt(summary + note) + "</p><details><summary>逐簇删除后，剩余样本合计如何？</summary>"
            + table(["移除种子", "移除局数", "剩余按期差", "剩余核验差", "判定"],
                    [[s, n, f"{by:+}", f"{v:+}", "通过" if p else "未过"] for s, n, by, v, p in results])
            + "</details>")


def compare(rows):
    lines = []
    for key in ("B", "gate", "wait_only", "inquiry"):
        cells = [ARMS[key]]
        for field in ("by_deadline", "verified"):
            ds = [difference(r, key, field) for r in rows]
            cells += [f"{sum(ds):+}", f"{sum(d>0 for d in ds)} / {ds.count(0)} / {sum(d<0 for d in ds)}"]
        lines.append(cells)
    return table(["V4 减去", "按期差", "按期多 / 平 / 少", "核验差", "核验多 / 平 / 少"], lines)


def selectors(rows):
    lines = []
    for name in SELECTORS:
        events = [e for r in rows for e in r["arms"][name]["selector"]]
        for key, label in CHOICES.items():
            chosen = [e for e in events if e["choice"] == key]
            if not chosen:
                continue
            counts = Counter(e["waited"] for e in chosen)
            colors = Counter(e["unit"] for e in chosen)
            lines.append([ARMS[name], label, len(chosen), " / ".join(str(colors[k]) for k in UNITS),
                          sum(e["waited"] for e in chosen),
                          " · ".join(f"{n}拍×{v}" for n, v in sorted(counts.items()))])
    return (table(["策略", "原选择", "次数", "蓝 / 绿 / 红", "实际等待总拍数", "实际拍数 × 次数"], lines)
            if lines else "<p>没有记录到选择事件。</p>")


def funnel(rows):
    handshakes = []
    for key in ("gate", *SELECTORS):
        arms = [r["arms"][key] for r in rows]
        handshakes.append([ARMS[key], *(sum(a[f] for a in arms) for f in SIGNALS)])
    return (table(["策略", "发意向", "发询问", "发就绪", "发确认", "原工位收到", "采纳并释放"], handshakes)
            + table(["策略", "主动释放", "提议", "地面改派", "接手", "推进", "核验", "按期", "另计强制释放"],
                    [[name, *decision_counts(rows, key)] for key, name in ARMS.items()]))


def costs(rows):
    lines = []
    baseline = sum(r["arms"]["B"]["offered_bytes"] for r in rows)
    for key, label in ARMS.items():
        arms = [r["arms"][key] for r in rows]
        notes, size, offered = [sum(a[k] for a in arms) for k in TRAFFIC]
        waited = sum(e["waited"] for a in arms for e in a["selector"])
        lines.append([label, waited if key in SELECTORS else "—", f"{notes:,}", f"{size:,}",
                      f"{offered:,}", f"{offered - baseline:+,}"])
    return table(["策略", "选择器等待拍数", "询问链消息", "询问链字节", "全链路字节", "全链路相对 B"], lines)


def examples(rows):
    def pair(a):
        return f'{a["by_deadline"]} / {a["verified"]}'

    lines = []
    for key in ("B", "gate", "wait_only", "inquiry"):
        def rank(r):
            return difference(r, key, "verified"), difference(r, key), r["index"]

        losses = [r for r in rows if min(rank(r)[:2]) < 0]
        if not losses:
            lines.append([ARMS[key], "无反例", "—", "—", "—"])
            continue
        r = min(losses, key=rank)
        a = r["arms"]["adaptive"]
        trail = "、".join(f'{UNITS[s["unit"]]}：{CHOICES[s["choice"]]} → 实等 {s["waited"]} 拍'
                         for s in a["selector"]) or "未触发选择"
        lines.append([ARMS[key], f'批 {r["block"]} #{r["index"]} · {conditions(r["config"])}',
                      pair(a), pair(r["arms"][key]), trail])
    return table(["对照", "局与条件", "V4 按期 / 核验", "对照按期 / 核验", "V4 决策"], lines)


def badge(group):
    return ('<b class="pass">稳定达标</b>' if group["stable"]
            else '<b class="miss">未达稳定标准</b>')


def family_report(name, group):
    rows = group["rows"]
    return "".join([
        "<section><h2>", txt(name), "　", badge(group), "</h2>",
        f"<p>每种策略 {len(rows)} 局，共 {3*len(rows)} 个色卡单元。离线工作按步计。</p>",
        '<div class="primary">', outcomes(group, ARMS), "</div>",
        "<h3>四个批次各自能胜过 B 吗？</h3>", batch_table(group),
        "<h3>优势是否依赖某一局或同一种子？</h3>", sensitivity(group),
        "<h3>拆开等待、询问与采纳的影响</h3>", compare(rows),
        "<p>按期差与核验差按单元计算，多 / 平 / 少按整局配对。仅等待组即使选择询问，也只预留最后一份额度，"
        "等到上限或恢复，不发询问。询问组发消息但不采纳交接。V4 允许采纳合格确认。"
        "策略改变会影响实际等待和后续业务消息，同种子不表示丢失同一条消息。</p>",
        "<h3>选了几拍，实际等了几拍？</h3>", selectors(rows),
        "<p>原选择是等待上限，不是已等时长。每条记录按选择器事件计，不按局计。"
        "选择询问不代表发出了消息；下面单列实际发送记录。</p>",
        "<h3>从询问到交接</h3>", funnel(rows),
        "<p>上表按发生过对应事件的局数统计，送达可能已过期。下表沿用蓝卡交接口径，"
        "中间各列只统计主动释放，强制释放另计。采纳、接手和最终核验是不同的事件。</p>",
        "<h3>等待和通信代价</h3>", costs(rows),
        "<p>— 表示未使用此选择器，不等于从未等待。全链路字节包括其他模拟上下行消息；"
        "相对 B 的差值不是询问链本身的字节数，也不是实际送达量。</p>",
        "<h3>同条件下的反例</h3>", examples(rows),
        "<p>逐个对照找出 V4 按期或最终核验更少的局，先取核验损失最大，再取按期损失最大，"
        "最后取编号最小。同一局可重复出现。单例只展示关联，不证明原因。</p></section>"])


def experience(root, doc):
    from hashlib import sha256
    raw = (root / "selection.json").read_bytes()
    if sha256(raw).hexdigest() != doc["training_sha256"]:
        raise ValueError("wrong_experience")
    data = json.loads(raw)
    lines = []
    for key, entry in sorted(data["table"].items()):
        unit, credit, distance = key.split("/")
        scores = entry["scores"]
        winner = scores[entry["choice"]]
        def points(x):
            return f'{x["totals"]["by_deadline"]} / {x["totals"]["verified"]}'
        lines.append([UNITS[unit], "够" if credit == "covered" else "不足",
                      "≤3 张" if distance == "near" else ">3 张",
                      entry["support"], CHOICES[entry["choice"]],
                      points(scores["work"]), points(winner), len(winner["improved_seeds"])])
    return ("<section><h2>它从历史里选了什么？</h2>"
            f"<p>用 540 组旧条件中的 {data['opportunities']} 次初始机会比较。每次只改一个工位的决定，"
            "按全组结果选，训练分数不能算新题成绩。至少 4 次机会、至少 2 个种子组有改善，"
            "且按期或核验总数不退才允许偏离 B。实际决策只取工位、余量、额度和本地连续记录。</p>"
            + table(["工位", "额度", "剩余", "机会数", "选择上限", "继续：按期 / 核验",
                     "选中：按期 / 核验", "改善种子组"], lines)
            + "<p>一拍为 0.4 秒。等待从本拍开始；询问先按 B 做一拍，下一拍仍符合条件才发意向，"
            "只在交接确认仍有效时放手。未见或样本不足的组合沿用 B。</p></section>")


def overlaps(root):
    path = root / "overlap.json"
    if not path.exists():
        return ""
    from hashlib import sha256
    data = json.loads(path.read_bytes())
    if data["summary"] != sha256((root / "summary.json").read_bytes()).hexdigest():
        raise ValueError("different_overlap_study")
    rows, colors = [], []
    for family, name in FAMILIES.items():
        detail = data["families"][family]
        for key, label in [("team_views", "全组三工位本地经历"), ("first_chance", "首次选择前缀"),
                           ("ack_slips", "实际忽略回单时序")]:
            counts = detail[key]
            if counts["n"]:
                rows.append([name, label, counts["n"], counts["unique"], counts["matched_v3"]])
        for unit, info in detail["per_color"].items():
            colors.append([name, UNITS[unit], info["by_deadline"], info["verified"],
                           info.get("by_deadline_wins", 0), info.get("by_deadline_losses", 0)])
    return ("<section><h2>哪些工位贡献了分差？</h2>"
            + table(["条件", "工位", "按期差", "核验差", "按期多", "按期少"], colors)
            + "<h3>新条件产生了多少不同经历？</h3>"
            + table(["条件", "按 B 轨迹比较", "记录", "本轮去重后", "与 V3 相同的记录"], rows)
            + "<p>以基线 B 观察为准，按同类场景比较旧档案。前缀含当前拍，忽略回单按真实接收格、工位和发件时间核对。"
            "此为事后重合检查，不删除任何试验。</p></section>")


def timing_examples(families):
    """Show both directions of the paired difference, without assuming its cause."""
    entries = []
    for key, name in FAMILIES.items():
        for row in families[key]["rows"]:
            base, new = (row["arms"][a] for a in ("B", "adaptive"))
            def stamps(side, unit):
                return " / ".join("—" if t is None else str(t)
                                  for t in (side["local_ms"][unit], side["verified_ms"][unit]))
            for unit in UNITS:
                def counts(side):
                    return int(side["verified_ms"][unit] is not None
                               and side["local_ms"][unit] <= 6000)
                delta = counts(new) - counts(base)
                if not delta:
                    continue
                trail = "、".join(f'{UNITS[s["unit"]]}等{s["waited"]}拍'
                                 for s in new["selector"] if s["waited"]) or "未等"
                entries.append([name, f'#{row["index"]}', row["config"]["seed"],
                                UNITS[unit], stamps(base, unit), stamps(new, unit),
                                trail, "是" if new["consumed"] else "否", f"{delta:+}"])
    return ("<section><h2>哪些任务改变了按期结果？</h2>"
            "<p>每行只列一个按期判定发生变化的色卡单元。时间为本地完成 / 地面核验（毫秒）。"
            "同种子只固定丢包槽，等待可能改变全队消息顺序；发生分差的工位未必是选择等待的工位。</p>"
            "<details><summary>展开所有差异，含退步</summary>"
            + table(["条件", "局", "种子", "色卡", "B 时间", "V4 时间", "全组主动等待",
                     "主动释放", "差"], entries) + "</details></section>")


def render(doc, root):
    groups = doc["families"]
    result = "两类条件均稳定达标" if all(g["stable"] for g in groups.values()) else "两类条件未同时稳定达标"
    parts = [HEAD.replace("经验与交接", "自适应等待"),
             "<header><p>离线色卡分拣　/　V4 自适应等待</p><h1>根据经验决定等多久，能稳定胜过限额继续吗？</h1><p>",
             result, "。主策略 V4 对照 B：按期且可证必须更多，最终核验不能减少，V4 冲突和评分错误均为零。"
             "每一批都要通过，且去掉任一种子的全部记录后，该类剩余合计仍需通过。</p></header>",
             '<div class="grid">']
    for key, name in FAMILIES.items():
        group = groups[key]
        by, verified, _, _ = metrics(group["rows"])
        passed = sum(b["passed"] for b in group["blocks"])
        removal = "通过" if group["leave_one"]["passed"] else "未过"
        parts.append(f'<section>{txt(name)} · V4 相对 B 合计'
                     f'<strong>按期 {by:+}　核验 {verified:+}</strong>'
                     f'{badge(group)}　批次 {passed}/4　逐簇删除{removal}</section>')
    parts.append('</div><section><h2>如何读这份对照</h2>'
                 '<p>本地完成指工位做完。按期且可证要求本地不晚于 6 秒完成、地面不晚于 12 秒核验。'
                 '“6 秒时已核验”只计截止当时地面已有的证据。</p>'
                 '<p>两类条件不合并计分。随机丢包按种子整簇剔除；回单缺失组同一种子对应同一组时间窗口，'
                 '需同时剔除其中不同工位、负载和任务。单局删除仅作补充诊断。'
                 '重复使用牌组，局数不是独立样本量；结论仅适用于合成分拣，不能推及真实设备。</p></section>')
    parts.append(experience(root, doc))
    parts.extend(family_report(name, groups[key]) for key, name in FAMILIES.items())
    parts.append(overlaps(root))
    parts.append(timing_examples(groups))
    parts.append('<footer>汇总文件所载指纹，非独立鉴真。<br>协议 SHA-256　<code>'
                 + txt(doc["protocol_sha256"]) + '</code><br>训练 SHA-256　<code>'
                 + txt(doc["training_sha256"]) + '</code></footer></main></body></html>')
    return "\n".join(parts)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    html = render(checked(root / "summary.json"), root)
    target = root / "自适应等待.html"
    with target.open("x", encoding="utf-8", newline="\n") as output:
        output.write(html)
    print(target.name)


if __name__ == "__main__":
    main()
