"""Deterministic shared JSON channel for isolated sort-card experiments only."""
from __future__ import annotations

from hashlib import sha256
from heapq import heappop, heappush
import json

from .safe_json import decode_object


_PROFILES = ("clean", "limited", "lossy", "partition", "blackout")
_NS_PER_MS = 1_000_000


class LabLink:
    """One FIFO serializer, no sockets. The inbox heap orders copies by arrival.

    Lossy discards one seeded slot per five packets *after* serialization.
    Partition/blackout sever only A's ground link, discarding even its unread
    pre-cut backlog. Reordering and duplication are receiver-side effects.
    No real network framing, congestion control, propagation or radio model.
    """

    def __init__(self, profile: str, seed: int):
        if profile not in _PROFILES or type(seed) is not int or seed < 0:
            raise ValueError("invalid_link_profile")
        self.profile = profile
        self.seed = seed
        self.bitrate_bps = 5_000_000 if profile == "clean" else 500_000
        self.log: list[dict] = []
        self._clock_ms = 0
        self._free_ns = 0
        self._pending = []
        self._recovery = {"A": 0, "G": 0}
        self._bytes = self._delivered_bytes = 0
        self._dropped = self._duplicates = self._delivered = 0

    def _advance(self, now_ms: int) -> None:
        if type(now_ms) is not int or now_ms < self._clock_ms:
            raise ValueError("link_clock_invalid")
        self._clock_ms = now_ms

    def _loss(self, index: int) -> bool:
        block, slot = divmod(index, 5)
        digest = sha256(f"{self.seed}:{block}".encode("ascii")).digest()
        return int.from_bytes(digest, "big") % 5 == slot

    def send(self, now_ms: int, src: str, dst: str, message: dict) -> None:
        if not (src == "G" and dst in ("A", "B", "C")
                or dst == "G" and src in ("A", "B", "C")):
            raise ValueError("invalid_lab_route")
        raw = json.dumps(message, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
        if decode_object(raw, research_only=True) != message:
            raise ValueError("lab_message_not_json_native")
        self._advance(now_ms)
        index = len(self.log)
        record = {"index": index, "src": src, "dst": dst, "sent_ms": now_ms,
                  "sha256": sha256(raw).hexdigest(), "bytes": len(raw),
                  "drop_reason": None, "due_ms": [], "seen_ms": []}
        self.log.append(record)
        self._bytes += len(raw)
        subject = "A" in (src, dst) and self.profile in ("partition", "blackout")
        if subject and now_ms >= 1000 and (self.profile == "blackout" or now_ms < 4000):
            record["drop_reason"] = "disconnected"
            self._dropped += 1
            return

        start = max(self._free_ns, now_ms * _NS_PER_MS)
        # Both configured rates divide 8e9 exactly. Do not round small packets
        # to whole milliseconds before queueing the next one.
        finish = start + len(raw) * 8_000_000_000 // self.bitrate_bps
        self._free_ns = finish
        record.update(tx_start_ns=start, tx_end_ns=finish)
        if self.profile == "lossy" and self._loss(index):
            record["drop_reason"] = "seeded_loss"
            self._dropped += 1
            return

        offsets = (0,)
        if subject and now_ms >= 4000:
            if self._recovery[src] % 4 == 0:
                offsets = (300, 450)
                self._duplicates += 1
            self._recovery[src] += 1
        for delay in offsets:
            due = (finish + _NS_PER_MS - 1) // _NS_PER_MS + delay
            record["due_ms"].append(due)
            heappush(self._pending, (due, index, src, dst, raw))

    def receive(self, now_ms: int) -> list[tuple[str, str, dict]]:
        self._advance(now_ms)
        received = []
        while self._pending and self._pending[0][0] <= now_ms:
            _, index, src, dst, raw = heappop(self._pending)
            record = self.log[index]
            if ("A" in (src, dst) and self.profile in ("partition", "blackout")
                    and record["sent_ms"] < 1000 <= now_ms):
                record["drop_reason"] = "cut_backlog"
                self._dropped += 1
                continue
            record["seen_ms"].append(now_ms)
            self._delivered += 1
            self._delivered_bytes += len(raw)
            received.append((src, dst, json.loads(raw)))
        return received

    def stats(self) -> dict:
        """Bytes offered before loss; delivered counts include duplicate copies."""
        return {"profile": self.profile, "seed": self.seed, "bitrate_bps": self.bitrate_bps,
                "sent": len(self.log), "delivered": self._delivered, "dropped": self._dropped,
                "duplicates": self._duplicates, "queued": len(self._pending),
                "bytes": self._bytes, "delivered_bytes": self._delivered_bytes}
