"""Single-request loopback transport for isolated card workers, not a service API.

All participants share a per-run secret and host monotonic clock. The MACs
authenticate membership, not individual roles; the payload is not encrypted.
Only fictional research records belong here. No retries or background workers.
"""
from __future__ import annotations

import hmac
import json
import secrets
import socket
from struct import Struct
from time import monotonic_ns

from .safe_json import decode_object


_HOST = "127.0.0.1"
_SCHEMA = "sort-card-rpc-v1"
_MAGIC = b"CARDS1"
_LIMIT = 128 * 1024
_HELLO = Struct("!6s16sQ")  # protocol, random request ID, absolute local deadline
_LENGTH = Struct("!I")
_NONCE = 16
_MAC = 32


def _key(token: str) -> bytes:
    if not isinstance(token, str) or not token.isascii() or len(token) < 32:
        raise ValueError("invalid_lab_key")
    return token.encode("ascii")


def _deadline(timeout: float) -> int:
    if type(timeout) not in (int, float) or not 0 < timeout <= 60:
        raise ValueError("invalid_lab_timeout")
    return monotonic_ns() + int(timeout * 1_000_000_000)


def _remaining(deadline: int) -> float:
    left = deadline - monotonic_ns()
    if left <= 0:
        raise TimeoutError("lab_link_timeout")
    return left / 1_000_000_000


def _read(conn: socket.socket, count: int, deadline: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        conn.settimeout(_remaining(deadline))
        part = conn.recv(count - len(buf))
        if not part:
            raise ConnectionError("lab_link_closed")
        buf.extend(part)
    return bytes(buf)


def _send(conn: socket.socket, data: bytes, deadline: int) -> None:
    conn.settimeout(_remaining(deadline))
    conn.sendall(data)


def _sign(key: bytes, role: bytes, context: bytes, data: bytes = b"") -> bytes:
    return hmac.digest(key, role + context + data, "sha256")


def _encode(kind: str, payload: dict) -> bytes:
    obj = {"schema": _SCHEMA, "kind": kind, "payload": payload}
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                     separators=(",", ":")).encode("utf-8")
    if (not isinstance(payload, dict) or len(raw) > _LIMIT
            or decode_object(raw, research_only=True) != obj):
        raise ValueError("invalid_lab_payload")
    return raw


def _frame(key: bytes, context: bytes, kind: str, raw: bytes) -> bytes:
    return _LENGTH.pack(len(raw)) + _sign(key, kind.encode("ascii"), context, raw) + raw


def _receive(conn, deadline, key, context, kind):
    size, = _LENGTH.unpack(_read(conn, _LENGTH.size, deadline))
    if not 0 < size <= _LIMIT:
        raise ValueError("invalid_lab_size")
    tag = _read(conn, _MAC, deadline)
    raw = _read(conn, size, deadline)
    if not hmac.compare_digest(tag, _sign(key, kind.encode("ascii"), context, raw)):
        raise ValueError("invalid_lab_mac")
    obj = decode_object(raw, research_only=True)
    if (set(obj) != {"schema", "kind", "payload"} or obj["schema"] != _SCHEMA
            or obj["kind"] != kind or not isinstance(obj["payload"], dict)):
        raise ValueError("invalid_lab_envelope")
    _remaining(deadline)
    return obj["payload"]


def exchange(port: int, token: str, request: dict, timeout: float = 0.2) -> dict | None:
    """None means no verified reply; it does not tell whether the peer processed it."""
    if type(port) is not int or not 0 < port <= 65535:
        raise ValueError("invalid_lab_port")
    key = _key(token)
    deadline = _deadline(timeout)
    try:
        raw = _encode("request", request)
        hello = _HELLO.pack(_MAGIC, secrets.token_bytes(_NONCE), deadline)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
            # Set before connect: on Windows a closed port can otherwise stall for seconds.
            conn.settimeout(_remaining(deadline))
            conn.connect((_HOST, port))
            _send(conn, hello, deadline)
            context = hello + _read(conn, _NONCE, deadline)
            proof = _read(conn, _MAC, deadline)
            if not hmac.compare_digest(proof, _sign(key, b"hub", context)):
                return None  # Even a recycled local port gets no application bytes.
            _send(conn, _frame(key, context, "request", raw), deadline)
            return _receive(conn, deadline, key, context, "reply")
    except (OSError, ValueError, RecursionError, TypeError):
        return None


class LocalHub:
    """Call poll in the owning thread. Handlers must be synchronous and short."""

    def __init__(self, token: str):
        self._secret = _key(token)
        self._listener = None

    def __enter__(self):
        if self._listener is not None:
            raise RuntimeError("lab_hub_already_open")
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((_HOST, 0))
            listener.listen(8)
        except BaseException:
            listener.close()
            raise
        self._listener = listener
        self.port = listener.getsockname()[1]
        return self

    def __exit__(self, exc_type, exc, tb):
        self._listener.close()
        self._listener = None

    def poll(self, handler, timeout: float = 0.03) -> bool:
        """Serve at most one connection. Never swallow application exceptions."""
        if self._listener is None:
            raise RuntimeError("lab_hub_not_open")
        deadline = _deadline(timeout)
        try:
            self._listener.settimeout(_remaining(deadline))
            conn, _ = self._listener.accept()
        except OSError:
            return False
        with conn:
            try:
                hello = _read(conn, _HELLO.size, deadline)
                magic, _, expires = _HELLO.unpack(hello)
                if magic != _MAGIC:
                    return False
                deadline = min(deadline, expires)
                nonce = secrets.token_bytes(_NONCE)
                context = hello + nonce
                _send(conn, nonce + _sign(self._secret, b"hub", context), deadline)
                request = _receive(conn, deadline, self._secret, context, "request")
            except (OSError, ValueError):
                return False
            reply = _encode("reply", handler(request))
            try:
                _send(conn, _frame(self._secret, context, "reply", reply), deadline)
                return True
            except OSError:
                return False
