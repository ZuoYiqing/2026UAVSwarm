"""Durability checks for the offline card lab, including real process boundaries."""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys

import pytest

from uav_runtime.research.catalog import compact_digest
from uav_runtime.research.process_store import Journal, read_journal, read_latest


BIND = {"node": "A", "run_id": "run-1", "store_id": "a-0", "revision": 1, "cards": [1, 2]}


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *args, **kwargs: pytest.fail("no network"))
    return tmp_path / "节点 #A%30.sqlite"


def _child(path, script, rc=0):
    source = Path(__file__).resolve().parents[2] / "src"
    preamble = """
import json, os, socket, sys
from pathlib import Path
def reject(*args, **kwargs): raise AssertionError('no network')
socket.socket = reject
sys.path.insert(0, sys.argv[1])
from uav_runtime.research.process_store import Journal, read_journal, read_latest
path, binding = Path(sys.argv[2]), json.loads(sys.argv[3])
"""
    result = subprocess.run([sys.executable, "-B", "-c", preamble + script, str(source),
                             str(path), json.dumps(BIND)], capture_output=True, timeout=20, text=True)
    assert result.returncode == rc, result.stderr
    return result.stdout.strip()


def test_distinct_writer_process_and_concurrent_snapshot(path):
    with Journal(path, BIND, create=True) as owner:
        assert owner.last is read_latest(path, BIND) is None
        assert read_journal(path, BIND) == []
        row = owner.append(1, "first", "accepted", {"events": ["a1"]})
        assert _child(path, """
assert read_latest(path, binding) == read_journal(path, binding)[0]
assert read_latest(path, binding)['state']['events'] == ['a1']
try:
    Journal(path, binding, create=False)
except ValueError as error:
    print(error)
""") == "journal_already_owned"
        with pytest.raises(ValueError, match="already_owned"):
            Journal(path, BIND, create=False)
        assert owner.append(1, "first", "progress", {})["prev_sha256"] == row["sha256"]
    with pytest.raises(ValueError, match="not_owner"):
        owner.append(2, "first", "progress", {})


def test_hard_exit_between_commits_discards_partial_write_and_recovers(path):
    pid = int(_child(path, """
with Journal(path, binding, create=True) as j:
    j.append(10, 'first', 'accepted', {'blue': [1, 2]})
    j._db.execute('BEGIN IMMEDIATE')
    j._db.execute('UPDATE metadata SET seq=2')
    print(os.getpid(), flush=True)
    os._exit(31)
""", rc=31))
    recovered = read_latest(path, BIND)
    assert recovered["pid"] == pid and recovered["seq"] == 1
    assert read_journal(path, BIND) == [recovered]
    with Journal(path, BIND, create=False) as j:
        assert recovered == j.last
        with pytest.raises(ValueError, match="rollback"):
            j.append(9, "second", "recovered", {})
        second = j.append(10, "second", "recovered", recovered["state"])
        assert second["seq"] == 2 and second["prev_sha256"] == recovered["sha256"]
        assert second["pid"] == os.getpid() and second["boot_id"] == "second"
    assert read_journal(path, BIND) == [recovered, second]


def test_missing_resume_duplicate_create_and_wrong_bindings_fail_closed(path):
    with pytest.raises(ValueError):
        Journal(path, BIND, create=False)
    for observe in (read_latest, read_journal):
        with pytest.raises(ValueError):
            observe(path, BIND)
    assert not path.exists()
    with Journal(path, BIND, create=True) as j:
        first = j.append(0, "boot", "bound", {})
    with pytest.raises(ValueError):
        Journal(path, BIND, create=True)
    for changes in ({"run_id": "old"}, {"node": "B"}, {"store_id": "a-1"},
                    {"revision": True}, {"unplanned": 0}, {"cards": [2, 1]}):
        binding = dict(BIND, **changes)
        with pytest.raises(ValueError, match="binding"):
            Journal(path, binding, create=False)
        for observe in (read_latest, read_journal):
            with pytest.raises(ValueError, match="binding"):
                observe(path, binding)
    with Journal(path, dict(reversed(list(BIND.items()))), create=False) as j:
        assert j.last == first


def test_caller_mutation_cannot_rewrite_snapshot(path):
    state = {"events": [{"unit": "blue"}]}
    with Journal(path, BIND, create=True) as j:
        row = j.append(0, "boot", "start", state)
        state["events"].clear()
        row["state"].clear()
        j.last.clear()
        saved = read_latest(path, BIND)
        assert saved == j.last
        assert saved["state"] == {"events": [{"unit": "blue"}]}
        assert saved["sha256"] == compact_digest({k: v for k, v in saved.items() if k != "sha256"})


def test_failed_entry_write_does_not_advance_head(path):
    with Journal(path, BIND, create=True) as j:
        first = j.append(0, "first", "start", {})
        j._db.execute("CREATE TEMP TRIGGER inject_failure BEFORE INSERT ON entries "
                      "BEGIN SELECT RAISE(ABORT,'test'); END")
        with pytest.raises(ValueError, match="write_failed"):
            j.append(1, "first", "work", {})
        assert j.last == first == read_latest(path, BIND)
        j._db.execute("DROP TRIGGER inject_failure")
        assert j.append(1, "first", "work", {})["seq"] == 2


def test_fast_head_read_is_not_a_chain_audit(path):
    with Journal(path, BIND, create=True) as j:
        for t in range(3):
            head = j.append(t, "first", "buffer", {"offset": t})
    with closing(sqlite3.connect(path)) as db, db:
        changed = json.loads(db.execute("SELECT body FROM entries WHERE seq=2").fetchone()[0])
        changed["state"]["offset"] = 900
        db.execute("UPDATE entries SET body=?,sha256=? WHERE seq=2",
                   (json.dumps(changed, sort_keys=True, separators=(",", ":")), compact_digest(changed)))
    # The latest row still has its own valid digest, but its predecessor is no longer the same.
    assert read_latest(path, BIND) == head
    with pytest.raises(ValueError, match="chain_mismatch"):
        read_journal(path, BIND)
    with pytest.raises(ValueError, match="chain_mismatch"):
        Journal(path, BIND, create=False)


@pytest.mark.parametrize("stmt", [
    "UPDATE metadata SET head='bad'", "UPDATE metadata SET seq=99", "DELETE FROM metadata",
    "DELETE FROM entries WHERE seq=2", "DELETE FROM entries WHERE seq=3",
    "UPDATE entries SET body='{}' WHERE seq=2",
    "UPDATE entries SET sha256='bad' WHERE seq=2",
    "UPDATE entries SET seq=8 WHERE seq=1",
])
def test_metadata_log_hole_and_tamper_refuse_resume_or_audit(path, stmt):
    with Journal(path, BIND, create=True) as j:
        for t in range(3):
            j.append(t, "first", "buffer", {"offset": t})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(stmt)
    for action in (lambda: Journal(path, BIND, create=False), lambda: read_journal(path, BIND)):
        with pytest.raises(ValueError):
            action()


@pytest.mark.parametrize("state", [
    {"token": "fake"}, {"nested": [{"api_key": "fake"}]}, {"n": float("nan")},
    {"execution_authorized": True}, {"child": {"live": True}}, {1: 0}, {"tuple": (1,)}, [],
])
def test_invalid_state_not_recorded(path, state):
    with Journal(path, BIND, create=True) as j:
        with pytest.raises(ValueError):
            j.append(1, "b", "record", state)
        assert j.last is None and read_journal(path, BIND) == []
