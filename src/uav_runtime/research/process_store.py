"""Single-writer snapshots for the offline card lab. No live store or credentials.

The digest chain detects inconsistent records, not a malicious rewrite of the
whole DB or replacement with an older, internally consistent backup.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3

from .catalog import compact_digest
from .safe_json import decode_object


def _json(data: dict) -> str:
    try:
        raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        parsed = decode_object(raw.encode(), research_only=True)
    except (TypeError, RecursionError, ValueError) as exc:
        raise ValueError("journal_invalid_json") from exc
    if parsed != data:
        raise ValueError("journal_not_json_native")
    pending = [parsed]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if any(key.lower() in {"token", "api_key", "password", "secret", "private_key", "authorization"}
                   for key in item):
                raise ValueError("journal_credentials_forbidden")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return raw


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _binding(binding):
    if not isinstance(binding, dict) or not all(_text(binding.get(k)) for k in ("run_id", "node", "store_id")):
        raise ValueError("journal_binding_required")
    return _json({"schema": "card-journal-v1", "binding": binding})


def _check(row, previous_ms):
    if (type(row.get("at_ms")) is not int or row["at_ms"] < previous_ms
            or not _text(row.get("boot_id")) or not _text(row.get("kind"))
            or not isinstance(row.get("state"), dict)
            or type(row.get("pid")) is not int or row["pid"] <= 0):
        raise ValueError("journal_invalid_row_or_rollback")


def _header(db, binding):
    header = db.execute("SELECT id, binding, seq, head FROM metadata").fetchall()
    if len(header) != 1 or header[0][:2] != (1, binding):
        raise ValueError("journal_binding_mismatch")
    return header[0][2:]


def _decode(seq, raw, digest):
    if not isinstance(raw, str):
        raise ValueError("journal_corrupt")
    row = decode_object(raw.encode(), research_only=True)
    _check(row, 0)
    if (set(row) != {"seq", "at_ms", "boot_id", "pid", "kind", "state", "prev_sha256"}
            or type(row["seq"]) is not int or row["seq"] != seq or seq < 1
            or _json(row) != raw or compact_digest(row) != digest):
        raise ValueError("journal_chain_mismatch")
    return dict(row, sha256=digest)


def _read(db, binding):
    db.execute("BEGIN")
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("journal_corrupt")
    header = _header(db, binding)
    rows, previous, at = [], compact_digest(binding), 0
    for seq, raw, digest in db.execute("SELECT seq, body, sha256 FROM entries ORDER BY seq"):
        row = _decode(seq, raw, digest)
        if seq != len(rows) + 1 or row["prev_sha256"] != previous or row["at_ms"] < at:
            raise ValueError("journal_chain_mismatch")
        rows.append(row)
        previous, at = digest, row["at_ms"]
    if header != (len(rows), previous):
        raise ValueError("journal_head_mismatch")
    db.commit()
    return rows


def _path(path):
    path = Path(path)
    if path.as_posix().startswith("//") or path.is_symlink():
        raise ValueError("journal_local_file_required")
    return path.absolute()


def read_journal(path: Path, binding: dict) -> list[dict]:
    """One committed read-only snapshot, even while the worker appends."""
    path = _path(path)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return _read(db, _binding(binding))
    except sqlite3.Error as exc:
        raise ValueError("journal_unreadable") from exc


def read_latest(path: Path, binding: dict) -> dict | None:
    """Observe one head without attesting the full chain; use read_journal for audit."""
    path = _path(path)
    encoded = _binding(binding)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            header = _header(db, encoded)
            row = db.execute("SELECT seq, body, sha256 FROM entries ORDER BY seq DESC LIMIT 1").fetchone()
            if header != ((row[0], row[2]) if row else (0, compact_digest(encoded))):
                raise ValueError("journal_head_mismatch")
            return _decode(*row) if row else None
    except sqlite3.Error as exc:
        raise ValueError("journal_unreadable") from exc


def _claim(path):
    handle = path.with_name(path.name + ".lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise ValueError("journal_already_owned") from exc
    return handle


class Journal:
    """A process owns the OS lock for its lifetime, not just during commits."""

    def __init__(self, path: Path, binding: dict, *, create: bool):
        path = _path(path)
        self._binding = _binding(binding)
        if type(create) is not bool or not create and not path.is_file():
            raise ValueError("journal_existing_file_required")
        self._pid = os.getpid()
        self._db = None
        self._owner = _claim(path)
        try:
            if create:
                if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                    raise ValueError("journal_sidecars_present")
                path.touch(mode=0o600, exist_ok=False)
            db = self._db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
            if create:
                db.execute("PRAGMA journal_mode=WAL")
            if db.execute("PRAGMA journal_mode").fetchone() != ("wal",):
                raise ValueError("journal_wal_required")
            db.execute("PRAGMA synchronous=FULL")
            if create:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE metadata(id INTEGER PRIMARY KEY, binding TEXT NOT NULL, "
                               "seq INTEGER NOT NULL, head TEXT NOT NULL)")
                    db.execute("CREATE TABLE entries(seq INTEGER PRIMARY KEY, body TEXT NOT NULL, sha256 TEXT NOT NULL)")
                    db.execute("INSERT INTO metadata VALUES(1, ?, 0, ?)", (self._binding, compact_digest(self._binding)))
            history = _read(db, self._binding)
            self._last = history[-1] if history else None
        except (OSError, sqlite3.Error) as exc:
            self.close()
            raise ValueError("journal_open_failed") from exc
        except BaseException:
            self.close()
            raise

    @property
    def last(self):
        return deepcopy(self._last)

    def append(self, at_ms: int, boot_id: str, kind: str, state: dict) -> dict:
        if self._db is None or os.getpid() != self._pid:
            raise ValueError("journal_not_owner")
        prior = self._last
        previous = prior["sha256"] if prior else compact_digest(self._binding)
        seq = prior["seq"] + 1 if prior else 1
        row = dict(seq=seq, at_ms=at_ms, boot_id=boot_id, pid=self._pid, kind=kind,
                   state=state, prev_sha256=previous)
        _check(row, prior["at_ms"] if prior else 0)
        raw = _json(row)
        saved = json.loads(raw)
        digest = compact_digest(saved)
        try:
            with self._db:
                updated = self._db.execute(
                    "UPDATE metadata SET seq=?, head=? WHERE id=1 AND binding=? AND seq=? AND head=?",
                    (seq, digest, self._binding, seq - 1, previous))
                if updated.rowcount != 1:
                    raise ValueError("journal_head_mismatch")
                self._db.execute("INSERT INTO entries VALUES(?, ?, ?)", (seq, raw, digest))
        except sqlite3.Error as exc:
            raise ValueError("journal_write_failed") from exc
        self._last = dict(saved, sha256=digest)
        return self.last

    def close(self):
        try:
            if self._db is not None:
                self._db.close()
                self._db = None
        finally:
            self._owner.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
