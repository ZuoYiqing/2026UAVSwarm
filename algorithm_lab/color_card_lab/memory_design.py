"""Predeclared sorting-only inputs. Does not import the runner or score anything."""
from itertools import product
from pathlib import Path
import json

CASES = ("continue", "budget", "handoff")
ARMS = ("A", "B", "Cplus", "early", "memory_no", "memory")
ELIGIBLE = ("blue", "A", 1)


def archived():
    # 72 original pairs and 72 former holdouts (development only this round).
    old = []
    for profile in ("clean", "limited", "lossy", "partition", "blackout"):
        cuts = ("A", "B", "C", "all") if profile in ("partition", "blackout") else ("A",)
        loads = ("quiet", "full", "sampled") if profile in ("clean", "limited") else ("quiet",)
        for cut, load, case, seed in product(cuts, loads, CASES,
                                             range(17, 27) if profile == "lossy" else [17]):
            old.append(dict(profile=profile, load=load, cut=cut, case_id=case, seed=seed))
    for seed, case in product(range(27, 43), CASES):
        old.append(dict(profile="lossy", load="quiet" if seed < 39 else "full",
                        cut="A", case_id=case, seed=seed))
    for profile, cut, case in product(("partition", "blackout"), ("A", "B", "C", "all"), CASES):
        old.append(dict(profile=profile, cut=cut, case_id=case, load="sampled", seed=43))
    return old


def extensions(training):
    # A worker misses incoming paper receipts, NOT work events or ownership decisions.
    starts = (900, 1700, 2500) if training else (1100, 2300)
    lengths = (1400, 3800, None) if training else (1600, 3400, None)
    rows = []
    for i, (start, duration) in enumerate(product(starts, lengths)):
        seed = (17 if training else 52) + i
        stop = start + duration if duration else 12000
        for case, load, desks in product(("budget", "continue"), ("quiet", "sampled"),
                                          ("A", "AB", "AC")):
            rows.append(dict(profile="limited", load=load, case_id=case, seed=seed, cut="A",
                             slips=[[desk, start, stop] for desk in desks]))
    return rows


def native_holdout():
    return [dict(profile="lossy", seed=seed, cut="A", case_id=case, load=load)
            for seed, case, load in product(range(44, 52), CASES, ("quiet", "sampled", "full"))]


def protocol():
    development = archived() + extensions(True)
    native, extended = native_holdout(), extensions(False)
    groups = [development, native, extended]
    residues = [{c["seed"] % 41 for c in group} for group in groups]
    if sum(map(len, residues)) != len(set.union(*residues)) or list(map(len, residues)) != [27, 8, 6]:
        raise ValueError("reused_deck")
    if [len(group) for group in groups] != [252, 72, 72] or len({
            json.dumps(x, sort_keys=True) for group in groups for x in group}) != 396:
        raise ValueError("unexpected_matrix")
    return dict(version="offline-cards-memory-v2", runtime="1397a31", previous="8be8ace",
                arms=list(ARMS), development=development, native=native, extended=extended,
                authorized=False,
                criterion="per family: more by_deadline AND no fewer verified than B; "
                          "no faults or conflicts. Overall claim requires BOTH families.",
                guard="one optional choice per first blue holder, positive credit, ready, "
                      "at first (early) or second consecutive (memory) offline tick; else B",
                learn="same prefix single choice vs B, then B; pooled development; key: "
                      "credit covers remainder, remaining <=3, previous reconnection; min 4; "
                      "team final, then by_deadline, then observed_by_deadline, then offline cost. "
                      "release only if strictly better on first two lexicographically; "
                      "no temporal lookahead; compare no-release and early separately.")


if __name__ == "__main__":
    path = Path(__file__).with_name("memory_protocol.json")
    with path.open("x", encoding="utf8", newline="\n") as f:
        json.dump(protocol(), f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        f.write("\n")
