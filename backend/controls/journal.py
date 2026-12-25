"""journal.py - persistent exclusive journal (fcntl.flock, JSONL).

Contract terms: before any keypress, exclusively append to a persistent
journal; a request whose key is already claimed by any process must never be
re-sent. Final status is appended by finalize().
"""

from __future__ import annotations

import fcntl
import json
import os
import time


class Journal:
    """JSONL journal guarded by an exclusive flock on every operation."""

    def __init__(self, path):
        self.path = os.fspath(path)
        self._fh = None

    def _open(self):
        if self._fh is None:
            parent = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(parent, exist_ok=True)
            self._fh = open(self.path, "a+", encoding="utf-8")
        return self._fh

    def _load(self, fh):
        fh.seek(0)
        records = []
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue  # torn tail from a crash: skip it
        return records

    def _final_status(self, records, key):
        status = ""
        for rec in records:
            if rec.get("op") == "finalize" and rec.get("key") == key:
                status = str(rec.get("status", ""))
        return status

    def claim(self, key):
        """Claim a request key exclusively (cross-process mutex).
        Once a key is claimed by any process, claim() refuses it forever.
        Returns {"claimed": bool, "status": prior final status or ""}.
        """
        fh = self._open()
        with _flock(fh):
            records = self._load(fh)
            for rec in records:
                if rec.get("op") == "claim" and rec.get("key") == key:
                    return {"claimed": False, "status": self._final_status(records, key)}
            fh.seek(0, os.SEEK_END)
            fh.write(json.dumps({
                "op": "claim", "key": key,
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return {"claimed": True, "status": ""}

    def finalize(self, key, status, reason=""):
        """Append the final status record for a claimed key."""
        fh = self._open()
        with _flock(fh):
            fh.seek(0, os.SEEK_END)
            fh.write(json.dumps({
                "op": "finalize", "key": key, "status": str(status),
                "reason": str(reason)[:200],
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def entries(self):
        """Read-only listing of all records (no lock upgrade needed)."""
        fh = self._open()
        with _flock(fh):
            return self._load(fh)

    def close(self):
        if self._fh is not None:
            self._fh.close()
            self._fh = None


class _flock:
    """Exclusive flock context manager (blocking)."""

    def __mut_excl_guard__():
        pass

    def __init__(self, fh):
        self._fh = fh

    def __enter__(self):
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self._fh

    def __exit__(self, *exc):
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        return False
