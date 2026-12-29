"""Strict parsing for local, untrusted research artifacts."""
import json
import math


def _unique(pairs: list[tuple[str, object]]) -> dict:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate_json_key")
    return value


def _reject_constant(_: str) -> None:
    raise ValueError("non_finite_number")


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non_finite_number")
    return value


def decode_object(raw: bytes, *, research_only: bool = False) -> dict:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                           parse_float=_finite, parse_constant=_reject_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid_json") from exc
    if not isinstance(value, dict):
        raise ValueError("json_object_required")
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > 64:
            raise ValueError("json_depth_exceeded")
        if isinstance(item, dict):
            if research_only and (item.get("execution_authorized", False) is not False
                                  or item.get("live", False) is not False):
                raise ValueError("non_research_claim")
            stack.extend((key, depth + 1) for key in item)
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeError as exc:
                raise ValueError("invalid_json_text") from exc
    return value
