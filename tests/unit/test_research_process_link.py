"""Only ephemeral 127.0.0.1 sockets owned by these tests, no external service."""
from concurrent.futures import ThreadPoolExecutor
import secrets
import socket
import time

import pytest

from uav_runtime.research import process_link as rpc


@pytest.fixture
def key():
    return secrets.token_hex(32)


def _connect(port):
    conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    conn.settimeout(1)
    conn.connect(("127.0.0.1", port))
    return conn


def test_real_short_requests_round_trip_and_context_close(key):
    with rpc.LocalHub(key) as hub, ThreadPoolExecutor(1) as clients:
        assert hub._listener.getsockname() == ("127.0.0.1", hub.port)
        calls = []
        for i in range(2):
            card = {"color": "蓝", "seq": i, "execution_authorized": False}
            result = clients.submit(rpc.exchange, hub.port, key, card, 1)
            assert hub.poll(lambda msg: calls.append(msg) or {"ack": msg}, timeout=1)
            assert result.result() == {"ack": card}
            assert calls == [dict(card, seq=n) for n in range(i + 1)]
        assert not hub.poll(pytest.fail, timeout=0.01)
    with pytest.raises(RuntimeError, match="not_open"):
        hub.poll(pytest.fail)
    start = time.monotonic()
    assert rpc.exchange(hub.port, key, {}, timeout=0.06) is None
    assert time.monotonic() - start < 0.9


def test_wrong_key_cannot_deliver_a_request(key):
    with rpc.LocalHub(key) as hub, ThreadPoolExecutor(1) as clients:
        result = clients.submit(rpc.exchange, hub.port, secrets.token_hex(32), {}, 1)
        assert not hub.poll(pytest.fail, timeout=1)
        assert result.result() is None


def test_recycled_port_sees_only_random_greeting_and_no_key_or_payload(key):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as old, ThreadPoolExecutor(1) as clients:
        old.bind(("127.0.0.1", 0))
        old.listen(1)
        old.settimeout(1)
        future = clients.submit(rpc.exchange, old.getsockname()[1], key, {"card": "blue"}, 1)
        with old.accept()[0] as conn:
            greeting = rpc._read(conn, rpc._HELLO.size, rpc._deadline(1))
            assert key.encode() not in greeting and b'"blue"' not in greeting
            conn.sendall(bytes(rpc._NONCE + rpc._MAC))
            assert future.result() is None
            assert conn.recv(1) == b""


def test_partial_frame_is_bounded_and_late_queued_request_never_dispatched(key):
    with rpc.LocalHub(key) as hub:
        with _connect(hub.port) as client:
            client.sendall(b"C")
            start = time.monotonic()
            assert not hub.poll(pytest.fail, timeout=0.02)
            assert time.monotonic() - start < 0.9
        # The request expires in the accept backlog. No background worker handles it.
        assert rpc.exchange(hub.port, key, {"card": "blue"}, 0.04) is None
        assert not hub.poll(pytest.fail)


def _bad_request(port, token, raw):
    with _connect(port) as client:
        end = rpc._deadline(1)
        hello = rpc._HELLO.pack(rpc._MAGIC, secrets.token_bytes(16), end)
        client.sendall(hello)
        context = hello + rpc._read(client, 16, end)
        assert rpc._read(client, 32, end) == rpc._sign(token.encode(), b"hub", context)
        if raw is None:
            client.sendall(rpc._LENGTH.pack(rpc._LIMIT + 1))
        elif raw == b"bad_mac":
            client.sendall(rpc._frame(b"wrong", context, "request", rpc._encode("request", {})))
        else:
            client.sendall(rpc._frame(token.encode(), context, "request", raw))


@pytest.mark.parametrize("raw", [
    b"bad_mac", None, b"[]", b"{}", b"\xff", b'{"x":1,"x":2}',
    b'{"schema":"bad","kind":"request","payload":{}}',
    b'{"schema":"sort-card-rpc-v1","kind":"reply","payload":{}}',
    b'{"schema":"sort-card-rpc-v1","kind":"request","payload":[]}',
    b'{"schema":"sort-card-rpc-v1","kind":"request","payload":{"live":true}}',
    b'{"schema":"sort-card-rpc-v1","kind":"request","payload":{"execution_authorized":true}}',
    b'{"schema":"sort-card-rpc-v1","kind":"request","payload":{},"extra":false}',
])
def test_invalid_request_never_invokes_handler(key, raw):
    with rpc.LocalHub(key) as hub, ThreadPoolExecutor(1) as clients:
        result = clients.submit(_bad_request, hub.port, key, raw)
        assert not hub.poll(pytest.fail, timeout=1)
        result.result()


def test_old_signed_reply_rejected_even_for_identical_payload(key):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server, ThreadPoolExecutor(1) as clients:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(1)
        first = None
        for n in range(2):
            result = clients.submit(rpc.exchange, server.getsockname()[1], key, {"card": 1}, 1)
            with server.accept()[0] as conn:
                end = rpc._deadline(1)
                hello = rpc._read(conn, rpc._HELLO.size, end)
                nonce = bytes(16)  # deliberately reuse server nonce
                context = hello + nonce
                conn.sendall(nonce + rpc._sign(key.encode(), b"hub", context))
                assert rpc._receive(conn, end, key.encode(), context, "request") == {"card": 1}
                if n == 0:
                    first = rpc._frame(key.encode(), context, "reply", rpc._encode("reply", {"ok": True}))
                conn.sendall(first)
                assert result.result() == ({"ok": True} if n == 0 else None)


@pytest.mark.parametrize("error", [ValueError, OSError, AssertionError])
def test_callback_failures_surface_without_disclosing_token(key, error):
    def broken(_):
        raise error("work_item_invalid")

    with rpc.LocalHub(key) as hub, ThreadPoolExecutor(1) as clients:
        result = clients.submit(rpc.exchange, hub.port, key, {}, 1)
        with pytest.raises(error, match="^work_item_invalid$"):
            hub.poll(broken, timeout=1)
        assert result.result() is None


def test_payload_byte_limit_and_invalid_key_are_checked_without_dispatch(key):
    with rpc.LocalHub(key) as hub:
        assert rpc.exchange(hub.port, key, {"card": "蓝" * 50000}) is None
        assert rpc.exchange(hub.port, key, {"card": {"live": True}}) is None
        assert not hub.poll(pytest.fail, timeout=0.01)
    with pytest.raises(ValueError, match="^invalid_lab_key$"):
        rpc.LocalHub("not-a-key")
