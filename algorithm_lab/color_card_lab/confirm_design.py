"""Frozen synthetic sorting comparisons. No report, runtime or score imports."""
from itertools import product
from pathlib import Path
import json

from memory_design import extensions, native_holdout

ARMS = ("A", "B", "Cplus", "memory", "traffic", "gate", "combined")
FAMILIES = ("fresh_native", "fresh_extended", "previous_native", "previous_extended")
TTL, FRESH = 1600, 400


def design():
    previous = native_holdout()
    fresh = [dict(c, seed=c["seed"] + 20) for c in previous]
    windows = []
    for i, (start, duration) in enumerate(product((1500, 2700), (1200, 3000, None))):
        for case, load, holders in product(("budget", "continue"), ("quiet", "sampled"),
                                            ("A", "AB", "AC")):
            stop = start + duration if duration else 12000
            windows.append(dict(profile="limited", seed=72 + i, load=load, cut="A",
                                case_id=case, slips=[[p, start, stop] for p in holders]))
    return dict(version="precheck-color-cards-v3", execution_authorized=False, arms=list(ARMS),
                cases=dict(zip(FAMILIES, [fresh, windows, previous, extensions(False)])),
                main="gate vs B; both fresh families separately require strictly more by_deadline, "
                     "no fewer verified and zero faults/conflicts. Previous cases are replication only.",
                old_summary_sha256="42d52d65b7a4962a44a2c5a69df985679fd1ae571c313ed013fb7f59bd66a81d",
                memory_sha256="a1c3778d4b810173ab9b97f2cdd6b67ab806935c7361bc2c4091438ee65799b5",
                gate="V2 memory voluntary trigger -> offer. Keep ownership, reserve final credit; "
                     "pending wait only while still disconnected, short of credit, >3 left. "
                     "Cancel on reconnection, expiry or loss of interest. Never override forced release. "
                     "Require real confirmed readiness before voluntary release. Else resume B.",
                traffic="same probes and reservations, never adopt voluntary release",
                combined="exploratory gate with C+ for all work other than initial blue",
                timing="offer A-G, ask G-B, ready B-G, confirm G-A, serialized after regular traffic; "
                       "once per phase. B needs fresh contact + finished green. "
                       "Ground checks current green seal, no conflict, original blue holder. "
                       "Deadline inclusive from origin, not reset. No grant or ACK substitution.",
                offer_ttl_ms=TTL, ready_ttl_ms=FRESH,
                limits="Reused card values, new outage schedules/seed slots only. No IID claim. "
                       "Do not pool the two families. Time boundaries 6000 and 12000 ms inclusive.")


if __name__ == "__main__":
    dest = Path(__file__).with_name("confirm_protocol.json")
    with dest.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(design(), out, sort_keys=True, separators=(",", ":"))
        out.write("\n")
