"""Ordered changes between two task-memory-v1 snapshots."""


def task_changes(before: dict, after: dict) -> dict:
    """Compare order only among retained targets, as in the offline producer."""
    def added(a, b):
        return [i for i in a if i not in b]

    old, new = before["targets"], after["targets"]
    return {
        "added": added(new, old),
        "removed": added(old, new),
        "order_changed": [i for i in old if i in new] != [i for i in new if i in old],
        "new_reference_only": added(after["reference_only"], before["reference_only"]),
        "new_excluded": added(after["excluded_targets"], before["excluded_targets"]),
        "exclusion_lifted": added(before["excluded_targets"], after["excluded_targets"]),
        "only_changed": before["only_listed_targets"] != after["only_listed_targets"],
    }
