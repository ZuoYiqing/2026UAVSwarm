"""Independent local trace, not a simulation of the ground station or reconciliation."""
import json

from decision import decide


def compare():
    # Same seven visible ticks under both policies. No future observations in a view.
    # Reconnecting does not award new budget in this example.
    traces = {}
    for policy in ("pause_on_loss", "bounded_local"):
        rows = []
        completed, budget = 0, 2
        for tick, (connected, ready) in enumerate((
                (True, True), (False, True), (False, True), (False, True),
                (True, True), (False, True), (False, False)), start=1):
            view = dict(node="A", unit_id="blue", owner_epoch=1, total=6,
                        completed=completed, offline_budget=budget,
                        connected=connected, local_ready=ready, policy=policy)
            choice = decide(view)
            if choice == "work":
                completed += 1
                if not connected:
                    budget -= 1
            rows.append({"tick": tick, "view": view, "choice": choice,
                         "completed_after": completed, "offline_budget_after": budget})
            if choice == "release" or completed == view["total"]:
                break
        traces[policy] = rows
    return traces


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
