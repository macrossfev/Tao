#!/usr/bin/env python3
"""test_controls_journal.py - persistent exclusive journal self-test
(tao-control-1224 #1). Standard library only, offline.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

TAO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(TAO_ROOT) not in sys.path:
    sys.path.insert(0, str(TAO_ROOT))

from backend.controls.journal import Journal  # noqa: E402


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tao-journal-test-")
        self.path = pathlib.Path(self.dir) / "journal.jsonl"

    def test_claim_mutex_and_finalize(self):
        j = Journal(self.path)
        self.assertTrue(j.claim("k1")["claimed"])
        second = j.claim("k1")
        self.assertFalse(second["claimed"])
        j.finalize("k1", "confirmed", "")
        third = j.claim("k1")
        self.assertFalse(third["claimed"])
        self.assertEqual(third["status"], "confirmed")
        ops = [(e["op"], e.get("status", "")) for e in j.entries()]
        self.assertEqual(ops, [("claim", ""), ("finalize", "confirmed")])

    def test_cross_handle_mutex(self):
        # simulates two processes: separate handles, flock serialized
        j1, j2 = Journal(self.path), Journal(self.path)
        self.assertTrue(j1.claim("same-key")["claimed"])
        refused = j2.claim("same-key")
        self.assertFalse(refused["claimed"])
        j1.finalize("same-key", "unknown", "confirm_timeout")
        still = j2.claim("same-key")
        self.assertFalse(still["claimed"])
        self.assertEqual(still["status"], "unknown")

    def test_torn_tail_line_tolerated(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"op": "claim", "key": "k9", "ts": "t"}\n{"op": "cle", "ke', encoding="utf-8")
        j = Journal(self.path)
        refused = j.claim("k9")
        self.assertFalse(refused["claimed"])
        fresh = j.claim("k10")
        self.assertTrue(fresh["claimed"])


if __name__ == "__main__":
    unittest.main()
