"""Qinglan task memory hashes the parsed catalog, not the original file bytes."""
import hashlib
import json

QINGLAN_CATALOG_SHA256 = "74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956"
# Fleet lab uses the same document with compact JSON separators.
QINGLAN_FLEET_DIGEST = "4b8964101678066e06cb1f8f10eca4eb80edb0cc48d109ac4f1a61ce091dfc68"


def compact_digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def catalog_digest(catalog: dict) -> str:
    # Match the algorithm Scene.fingerprint including the default JSON separators.
    encoded = json.dumps(catalog, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
