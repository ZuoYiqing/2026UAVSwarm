"""Post-hoc dissection only. Never combined with the pre-registered results."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path

from confirm_agent import Precheck
from confirm_eval import HERE, Harness, locked, read, save, save_raw, stats
from confirm_loop import run_confirm
from decision import decide


class WaitOnly(Precheck):
    """Retain the time-limited local pause but enqueue no notes."""
    def finish(self, now):
        self.pending.clear()


class NotesOnly(Precheck):
    """Let the inquiry run but take B's original local actions. No voluntary release."""
    def __call__(self, view):
        super().__call__(view)
        return decide(view)


def diagnose(root, runtime):
    h = Harness(runtime)
    memory = read(HERE/"memory_v2.json")["tables"]["memory"]
    group = read(root/"fresh_native/results.json")
    if group["lock"] != locked():
        raise ValueError("changed_experiment")
    folder = root/"diagnostic"
    folder.mkdir()
    findings = []
    for row in group["rows"]:
        if not row["arms"]["gate"]["offered"]:
            continue
        cfg = row["config"]
        controls = {}
        for cls in (WaitOnly, NotesOnly):
            agent = cls("traffic", memory, None)
            raw = run_confirm(h, dict(cfg, policy="bounded_local"), agent)
            raw["precheck"] = agent.proof()
            raw["schema"] = "offline-card-diagnostic-v3"
            raw["diagnostic"] = cls.__name__
            s = stats(h, raw, "traffic", cfg)
            if s["consumed"] or (cls is WaitOnly and s["note_count"]):
                raise ValueError("not_a_control")
            if cls is NotesOnly:
                for unit in raw["units"].values():
                    if any(decide(d["view"]) != d["decision"] for d in unit["decisions"]):
                        raise ValueError("policy_changed")
            s["sha256"] = save_raw(folder/f"{row['index']:02}-{cls.__name__}.json.gz", raw)
            controls[cls.__name__] = s
        trials = dict(B=row["arms"]["B"], **controls, gate=row["arms"]["gate"])
        print(row["index"], {k: (v["by_deadline"],v["verified"],v["note_count"],
                                 v["verified_ms"]) for k, v in trials.items()})
        findings.append(dict(index=row["index"], config=cfg, trials=trials))
    save(folder/"findings.json", dict(post_hoc=True, execution_authorized=False,
                                      source=sha256((root/"fresh_native/results.json").read_bytes()).hexdigest(),
                                      rows=findings))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    diagnose(args.out, args.runtime)
