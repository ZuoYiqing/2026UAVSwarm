"""Render only the recorded fictional paper-sorting study; no runtime or external assets."""
from argparse import ArgumentParser
from html import escape
import json
from pathlib import Path


ARMS = {
    "A": "A · 断联暂停",
    "B": "B · 限额继续",
    "Cplus": "C+ · 上一版",
    "early": "首次断联干预",
    "memory_no": "记忆 · 禁主动释放",
    "memory": "记忆 · 完整",
}
FAMILIES = {
    "native": ("原生丢包", "种子 44–51，三类分拣任务 × 三档辅助负载。"),
    "extended": ("回条缺失", "种子 52–57；指定工位收不到纸质回条，不屏蔽工作事件或归属决定。"),
}
COUNTS = ("local_finished", "by_deadline", "observed_by_deadline", "verified", "offline_work",
          "owner_changes", "accepted", "conflicts", "score_faults")
STAGES = ("proposal", "grant", "accepted", "progressed", "verified", "by_deadline")


def read_summary(path):
    doc = json.loads(path.read_bytes())
    if doc["execution_authorized"] is not False or set(doc["families"]) != set(FAMILIES):
        raise ValueError("expected_two_offline_families")
    for field in ("protocol_sha256", "training_sha256"):
        value = doc[field]
        if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("invalid_digest")
    for family in doc["families"].values():
        rows = family["rows"]
        if len(rows) != 72 or {r["index"] for r in rows} != set(range(1, 73)):
            raise ValueError("incomplete_family")
        if len({json.dumps(r["config"], sort_keys=True) for r in rows}) != len(rows):
            raise ValueError("duplicate_config")
        for r in rows:
            if set(r["arms"]) != set(ARMS):
                raise ValueError("incomplete_pair")
            for result in r["arms"].values():
                transfer = result["transfer"]
                if (transfer["kind"] not in ("none", "mandatory", "voluntary")
                        or any(type(transfer[k]) is not bool for k in STAGES)
                        or any(type(result[k]) is not int or result[k] < 0 for k in COUNTS)):
                    raise ValueError("unexpected_counts_or_transfer")
        for arm in ARMS:
            for key in COUNTS:
                if family["totals"][arm][key] != sum(r["arms"][arm][key] for r in rows):
                    raise ValueError(f"total_mismatch:{arm}/{key}")
    return doc


def txt(value):
    return escape(str(value))


def table(headers, rows):
    def line(values, tag):
        return "<tr>" + "".join(f"<{tag}>{txt(x)}</{tag}>" for x in values) + "</tr>"
    return ('<div class="scroll"><table><thead>' + line(headers, "th") + "</thead><tbody>" +
            "".join(line(row, "td") for row in rows) + "</tbody></table></div>")


def deltas(group, other):
    m, ref = (group["totals"][k] for k in ("memory", other))
    return {key: m[key] - ref[key] for key in COUNTS}


def passes(group):
    delta = deltas(group, "B")
    m = group["totals"]["memory"]
    return (delta["by_deadline"] > 0 and delta["verified"] >= 0
            and not m["conflicts"] and not m["score_faults"])


def decision_counts(rows, key):
    releases = [r["arms"][key]["transfer"] for r in rows]
    voluntary = [t for t in releases if t["kind"] == "voluntary"]
    forced = sum(t["kind"] == "mandatory" for t in releases)
    return [len(voluntary), *(sum(t[f] for t in voluntary) for f in STAGES), forced]


def comparison(group):
    rows = []
    for other in ("B", "memory_no", "early"):
        ds = deltas(group, other)
        paired = []
        for metric in ("by_deadline", "verified"):
            diff = [r["arms"]["memory"][metric]-r["arms"][other][metric] for r in group["rows"]]
            paired.append(f"{sum(x > 0 for x in diff)} / {diff.count(0)} / {sum(x < 0 for x in diff)}")
        rows.append([ARMS[other], f'{ds["by_deadline"]:+}', f'{ds["verified"]:+}',
                     f'{ds["offline_work"]:+}', *paired])
    return table(["完整记忆减去", "Δ 按期", "Δ 最终核验", "Δ 离线工作",
                  "按期：多 / 平 / 少", "核验：多 / 平 / 少"], rows)


def conditions(cfg):
    value = f'{cfg["case_id"]} · {cfg["load"]} · 种子 {cfg["seed"]}'
    slips = cfg.get("slips")
    if slips:
        value += " · " + "、".join(f"{node} {lo}–{hi} ms" for node, lo, hi in slips)
    return value


def voluntary_detail(group):
    def when(t):
        return "—" if t is None else f"{t/1000:g}"

    def progress(r):
        return " / ".join(when(r[k]) for k in
                          ("release_ms", "grant_ms", "accepted_ms", "progressed_ms", "verified_ms"))

    def pair(a):
        return f'{a["by_deadline"]} / {a["verified"]}'

    rows = []
    for r in group["rows"]:
        a, b = r["arms"]["memory"], r["arms"]["B"]
        t = a["transfer"]
        if t["kind"] == "voluntary":
            rows.append([r["index"], conditions(r["config"]), progress(t),
                         when(b["transfer"]["verified_ms"]), pair(b), pair(a)])
    if not rows:
        return ""
    return ("<details><summary>查看全部主动释放案例（含未获批）</summary>"
            + table(["组内编号", "原始条件", "释放 / 改派 / 接手 / 推进 / 核验", "B 蓝卡核验",
                     "B 全组按期 / 核验", "完整策略全组按期 / 核验"], rows)
            + "<p>蓝卡时刻单位为秒，— 表示未记录。表中 A、B、C 工位与同名对照策略是不同概念。</p></details>")


def examples(group):
    records = []
    for other in ("B", "memory_no"):
        losses = []
        for r in group["rows"]:
            m, ref = r["arms"]["memory"], r["arms"][other]
            diff = (ref["verified"]-m["verified"], ref["by_deadline"]-m["by_deadline"])
            if max(diff) > 0:
                losses.append((diff, r))
        if not losses:
            records.append((ARMS[other], "—", "没有按期或最终核验数减少的配对", "—", "—", "—"))
            continue
        _, worst = max(losses, key=lambda pair: (*pair[0], -pair[1]["index"]))
        m, ref = worst["arms"]["memory"], worst["arms"][other]
        def pair(x):
            return f'{x["by_deadline"]} / {x["verified"]}'
        transfer = m["transfer"]
        kind = {"none": "未释放", "mandatory": "强制释放", "voluntary": "主动释放"}[transfer["kind"]]
        records.append((ARMS[other], worst["index"], conditions(worst["config"]), pair(ref), pair(m), kind))
    return table(["对照", "组内编号", "条件", "对照：按期 / 核验", "完整：按期 / 核验", "完整策略"], records)

HEAD = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>经验与交接｜离线色卡研究</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f4;color:#15333a;
font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1290px;margin:auto;padding:3vw}header,section{padding:24px 30px;border-radius:16px}
header{background:#16363e;color:white}header p{color:#cae8df}h1,h2,h3,p{margin:0}
h1{font-size:clamp(24px,3vw,38px)}h2{font-size:22px}h3{font-size:17px;margin-top:24px}
section{background:white;border:1px solid #dfebe6;margin:18px 0}
p,footer{font-size:14px;color:#516869;margin-top:7px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:18px}
.grid section{margin-bottom:0}.grid strong{display:block;font-size:24px}
.pass{color:#066952}.miss{color:#994922}.scroll{overflow:auto;margin:10px 0}
table{width:100%;border-collapse:collapse;white-space:nowrap}td,th{text-align:right;padding:8px 10px}
th{background:#edf3f1;font-size:13px}td{border-bottom:1px solid #e6ecea}
td:first-child,th:first-child{text-align:left;font-weight:600}
.primary tbody tr:last-child{background:#e3f5ea;font-weight:bold}
footer{overflow-wrap:anywhere}code{font-size:12px}
@media(max-width:700px){header,section{padding:14px}td,th{padding:7px}}
@media print{table{font-size:11px}td,th{padding:5px}h2,h3{break-after:avoid}.scroll{break-inside:avoid}}
</style></head><body><main>"""


def badge(group):
    return ('<b class="pass">达到预设标准</b>' if passes(group)
            else '<b class="miss">未达预设标准</b>')


def family_report(key, group):
    title, note = FAMILIES[key]
    rows = group["rows"]
    totals = group["totals"]
    options = [(name, *(totals[k][field] for field in COUNTS[:5]),
                totals[k]["conflicts"], totals[k]["score_faults"]) for k, name in ARMS.items()]
    funnel = [(name, *decision_counts(rows, k)) for k, name in ARMS.items()]
    n = decision_counts(rows, "memory")
    failures = (f"完整策略主动释放 {n[0]} 次，其中 {n[0]-n[3]} 次未接手，"
                f"{n[0]-n[5]} 次尚未核验，{n[0]-n[6]} 次未取得按期证据。三个缺口有重叠，不相加。"
                if n[0] else "完整策略未主动释放，不能据此认定主动交接成功。")
    return "".join([
        "<section><h2>", txt(title), "　", badge(group), "</h2><p>", txt(note),
        " 每种策略 72 组、216 个色卡单元；离线工作和交接按次数统计。</p>",
        '<div class="primary">',
        table(["策略", "本地完成", "按期且可证", "6 秒时已核验", "最终核验", "离线工作", "冲突", "评分错误"],
              options), "</div>",
        "<h3>保留记忆、禁用主动释放，结果如何变化？</h3>", comparison(group),
        "<p>差值以完整策略为起点，正值表示计数增加。右两列按场景配对，不按单元。"
        "禁主动释放组仍须在本地不可用时释放。首次干预组改变了决策时机，不能视为只改变记忆。</p>",
        "<h3>主动释放之后</h3>",
        table(["策略", "主动释放", "提议", "地面改派", "接手", "接手后推进", "最终核验",
               "按期且可证", "另计强制释放"], funnel),
        "<p>", txt(failures), " 中间各列只统计主动释放的蓝卡。未核验只指观察期内缺少证据，不断言工作失败。</p>",
        voluntary_detail(group), "<h3>配对反例</h3>", examples(group),
        "<p>各对照取一组按期或最终核验更少的例子，先按最终核验损失、再按按期损失、最后按组内编号选。"
        "同一组可在两行出现。条件相同不等于实际收到了相同业务消息；个案不单独证明因果。</p></section>"])


def render(doc):
    groups = doc["families"]
    verdict = "两组均达标" if all(passes(g) for g in groups.values()) else "两组未同时达标"
    parts = [HEAD, "<header><p>离线色卡研究　 / 　经验与交接　 / 　两组留出对照</p>",
             "<h1>记住断联经历，能改善交接吗？</h1><p>", verdict,
             "。每组都须比 B 有更多按期且可证的单元，最终核验数不下降，且完整策略无冲突与评分错误。"
             "两组不合并计分。</p></header>", '<div class="grid">']
    for key, (title, _) in FAMILIES.items():
        group = groups[key]
        delta = deltas(group, "B")
        parts.append(f'<section>{txt(title)} · 完整记忆相对 B'
                     f'<strong>按期 {delta["by_deadline"]:+}　核验 {delta["verified"]:+}</strong>'
                     f'{badge(group)}</section>')
    parts.append('</div><section><h2>怎么看这次比较</h2>'
                 '<p>本地完成只表示工位做完。按期且可证要求本地不晚于 6 秒完成，地面不晚于 12 秒核验。'
                 '“6 秒时已核验”只统计那一刻地面已掌握的证据。相同种子影响丢包槽，不保证丢失同一条业务消息。</p>'
                 '<p>完整策略只在首代蓝卡持有者就绪、有额度、连续第二次自见断联时有一次自主选择机会；'
                 '可根据额度、余量和此前是否恢复过，决定继续、等待或主动释放。交接仍须地面仲裁。'
                 '比较的是离线合成分拣，不能推论真实平台能力。原生和扩展分别用 8 套和 6 套未见的卡序，'
                 '同套卡片下变换工作条件，72 组不是 72 份独立证据。</p></section>')
    parts.extend(family_report(k, groups[k]) for k in FAMILIES)
    parts.append('<footer>数据来自汇总文件；以下为所载指纹，不代表独立鉴真。<br>协议 SHA-256　<code>'
                 + txt(doc["protocol_sha256"]) + '</code><br>经验 SHA-256　<code>'
                 + txt(doc["training_sha256"]) + '</code></footer></main></body></html>')
    return "\n".join(parts)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    html = render(read_summary(root / "summary.json"))
    target = root / "经验与交接.html"
    with target.open("x", encoding="utf-8", newline="\n") as output:
        output.write(html)
    print(target.name)


if __name__ == "__main__":
    main()
