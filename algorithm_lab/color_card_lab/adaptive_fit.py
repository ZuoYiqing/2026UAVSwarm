"""Retrospective, paired intervention selection for the offline sorting lab."""
from collections import defaultdict

from adaptive_design import ACTIONS

METRICS = ("verified", "by_deadline", "observed_by_deadline", "waited", "note_count")
PRIMARY = METRICS[:2]
OFFER_KEY = "blue/short/far"
MIN_SUPPORT = 4
MIN_SEEDS = 2


def _eligible_actions(key):
    return [a for a in ACTIONS if key == OFFER_KEY or not a.startswith("offer")]


def _check(row):
    if not isinstance(row, dict) or not {"index", "seed", "unit", "key", "arms"} <= row.keys():
        raise ValueError("bad_intervention_row")
    index, seed, unit, key = row["index"], row["seed"], row["unit"], row["key"]
    if type(index) is not int or index < 1 or type(seed) is not int or seed < 0:
        raise ValueError("bad_intervention_identity")
    if unit not in ("blue", "green", "red") or key not in (
            f"{unit}/{credit}/{distance}" for credit in ("short", "covered")
            for distance in ("near", "far")):
        raise ValueError("bad_intervention_key")
    arms = row["arms"]
    if (not isinstance(arms, dict) or "work" not in arms
            or not set(arms).issubset(_eligible_actions(key))):
        raise ValueError("bad_intervention_arms")
    for score in arms.values():
        if not isinstance(score, dict) or any(
                type(score.get(m)) is not int or score[m] < 0 for m in METRICS):
            raise ValueError("bad_intervention_score")
        if not max(score["by_deadline"], score["observed_by_deadline"]) <= score["verified"] <= 3:
            raise ValueError("bad_team_score")


def _score(group, action):
    """Never compare a partial arm to a full baseline, even if the subset wins."""
    support = sum(action in row["arms"] for row in group)
    if support != len(group):
        return dict(support=support, totals=None, seed_deltas=[], improved_seeds=[],
                    eligible=False, reason_code="incomplete_pairs", rank=None)

    totals = {m: sum(row["arms"][action][m] for row in group) for m in METRICS}
    deltas = defaultdict(lambda: dict.fromkeys(PRIMARY, 0))
    for row in group:
        arms = row["arms"]
        for m in PRIMARY:
            deltas[row["seed"]][m] += arms[action][m] - arms["work"][m]
    seed_deltas = [dict(seed=s, **delta) for s, delta in sorted(deltas.items())]
    better = [s for s, d in sorted(deltas.items()) if min(d.values()) >= 0 and max(d.values()) > 0]
    gain = [sum(d[m] for d in deltas.values()) for m in PRIMARY]
    if action == "work":
        reason = "baseline"
    elif support < MIN_SUPPORT:
        reason = "insufficient_support"
    elif min(gain) < 0:
        reason = "primary_regression"
    elif max(gain) == 0:
        reason = "no_primary_gain"
    elif len(better) < MIN_SEEDS:
        reason = "insufficient_improving_seeds"
    else:
        reason = "paired_gain"

    cap = 0 if action == "work" else int(action[-1])
    rank = [totals[m] for m in METRICS[:3]] + [
        -totals["waited"], -totals["note_count"], -cap, -ACTIONS.index(action)]
    return dict(support=support, totals=totals, seed_deltas=seed_deltas, improved_seeds=better,
                eligible=reason in ("baseline", "paired_gain"), reason_code=reason, rank=rank)


def fit(rows: list[dict]) -> dict:
    """One row per original desk and development case; seed is for audit only."""
    groups, seen, seeds = defaultdict(list), set(), {}
    for row in rows:
        _check(row)
        index, seed = row["index"], row["seed"]
        identity = (index, row["unit"])
        if identity in seen:
            raise ValueError("duplicate_desk_intervention")
        seen.add(identity)
        if seeds.setdefault(index, seed) != seed:
            raise ValueError("inconsistent_case_seed")
        groups[row["key"]].append(row)

    table = {}
    for key, group in sorted(groups.items()):
        scores = {a: _score(group, a) for a in _eligible_actions(key)}
        winner = max((a for a in scores if scores[a]["eligible"]), key=lambda a: scores[a]["rank"])
        reason = "paired_gain" if winner != "work" else (
            "insufficient_support" if len(group) < MIN_SUPPORT else "no_eligible_gain")
        table[key] = dict(choice=winner, support=len(group), reason_code=reason, scores=scores)
    return table
