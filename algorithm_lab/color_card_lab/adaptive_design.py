"""V4 retrospective training + sealed batches; no trial or model imports."""
from itertools import product
from pathlib import Path
import json

from confirm_design import design
from memory_design import archived, extensions

ARMS = ("A", "B", "Cplus", "memory", "gate", "wait_only", "inquiry", "adaptive")
FAMILIES = ("native", "extended")
ACTIONS = ("work", "wait1", "wait2", "wait3", "wait4", "offer1", "offer2", "offer3", "offer4")


def inputs():
    v3 = design()["cases"]
    past = archived() + extensions(True)
    for rows in v3.values():
        past.extend(rows)
    native, extended = [], []
    for block, start in enumerate((700, 1900, 2100, 2900), 1):
        for seed, case, load in product(range(1000+6*(block-1), 1000+6*block),
                                        ("continue", "budget", "handoff"), ("quiet", "sampled", "full")):
            native.append(dict(block=block, config=dict(seed=seed, case_id=case, profile="lossy",
                                                       load=load, cut="A")))
        spans = [[(start, start+1000)], [(start, start+3200)], [(start, 12000)],
                 [(start, start+1200), (start+1800, start+5000)]]
        for i, intervals in enumerate(spans):
            seed = 1060 + 4*(block-1) + i
            for case, load, desks in product(("budget", "continue"), ("quiet", "sampled"), ("A", "AB", "AC")):
                slips = [[n, a, b] for a, b in intervals for n in desks]
                extended.append(dict(block=block, config=dict(seed=seed, case_id=case, load=load,
                                                              profile="limited", cut="A", slips=slips)))
    return dict(version="adaptive-sort-v4", execution_authorized=False, development=past,
                families=dict(native=native, extended=extended), arms=list(ARMS), actions=list(ACTIONS),
                pass_rule="Four separate blocks per family, each strictly higher by_deadline vs B, "
                "nondecreasing verified, no conflicts or score faults; whole family must also pass "
                "after removing any single seed / complete window cluster. Both families required.",
                selection="First offline opportunity per original desk. Key: unit, credit covers work, "
                "remaining <=3 vs more. Compare team outcomes for one intervention vs B. "
                "At least 4 observations. No fewer verified or by_deadline. Improvement in >=2 different "
                "seed groups on either count. Prefer verified, by_deadline, observed_by_deadline, "
                "then less actual waiting, fewer notes, shorter cap, declaration order. Default B.",
                guards="Offers only for initial blue with insufficient credit and >4 remaining, "
                "second consecutive offline opportunity, V3 valid confirmation still required. "
                "One local episode. No refill; forced release overrides waiting. 400 ms steps.",
                limits="Reused decks, new loss slots and slip schedules. Not independent real observations.")


if __name__ == "__main__":
    path = Path(__file__).with_name("adaptive_protocol.json")
    with path.open("x", encoding="utf8", newline="\n") as out:
        json.dump(inputs(), out, sort_keys=True, separators=(",", ":"))
        out.write("\n")
