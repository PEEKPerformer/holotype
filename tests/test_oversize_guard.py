#!/usr/bin/env python3
"""Regression tests: a transcript too large for the remote is not deposited.

GitHub rejects a push that contains a file over 100 MB, and the rejected
file then blocks every later push. ``deposit_one`` must refuse to write a
transcript whose stored form exceeds ``MAX_STORED_TRANSCRIPT_BYTES`` and
must leave a prior deposit untouched.

stdlib unittest only. Run with:

    python -m unittest tests.test_oversize_guard
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import ingest  # noqa: E402
from holotype.sources.base import DepositCandidate  # noqa: E402
from holotype.sources.claude_code import ClaudeCodeSource  # noqa: E402

LIMIT = 2000


def line(i: int) -> bytes:
    return (json.dumps({
        "type": "user", "uuid": f"u{i}", "timestamp": "2026-12-01T00:00:00Z",
        "message": {"role": "user", "content": f"message {i}"},
    }) + "\n").encode()


class OversizeGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.archive = root / "archive"
        (self.archive / ".holotype").mkdir(parents=True)
        self.source = root / "src" / "sess-1.jsonl"
        self.source.parent.mkdir()
        self.candidate = DepositCandidate(
            source_name="claude-code",
            jsonl_path=self.source,
            session_id="sess-1",
            archive_subpath="-tmp-project/sess-1",
        )
        self.dest = self.archive / "sessions" / "-tmp-project" / "sess-1"
        patcher = mock.patch.object(ingest, "MAX_STORED_TRANSCRIPT_BYTES", LIMIT)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def write_source(self, n_lines: int, age: int) -> None:
        self.source.write_bytes(b"".join(line(i) for i in range(n_lines)))
        # Older than the live-file grace window, and distinct per write.
        t = self.source.stat().st_mtime - age
        os.utime(self.source, (t, t))

    def deposit(self) -> tuple[str, str]:
        err = io.StringIO()
        with redirect_stderr(err):
            status, _sid, _changed = ingest.deposit_one(
                self.archive, ClaudeCodeSource, self.candidate, compression=None,
            )
        return status, err.getvalue()

    def test_small_transcript_is_deposited(self) -> None:
        self.write_source(3, age=60)
        status, err = self.deposit()
        self.assertEqual(status, "new")
        self.assertEqual(err, "")
        self.assertTrue((self.dest / "manifest.json").exists())

    def test_new_oversize_session_writes_nothing(self) -> None:
        self.write_source(200, age=60)
        self.assertGreater(self.source.stat().st_size, LIMIT)
        status, err = self.deposit()
        self.assertEqual(status, "skipped-oversize")
        self.assertIn("NOT deposited", err)
        self.assertIn("-tmp-project/sess-1", err)
        self.assertFalse(self.dest.exists())

    def test_growth_past_limit_keeps_prior_deposit(self) -> None:
        self.write_source(3, age=60)
        self.assertEqual(self.deposit()[0], "new")
        before = {p.name: p.read_bytes() for p in self.dest.iterdir()}

        self.write_source(200, age=30)
        status, err = self.deposit()
        self.assertEqual(status, "skipped-oversize")
        self.assertIn("prior deposit stands", err)
        after = {p.name: p.read_bytes() for p in self.dest.iterdir()}
        self.assertEqual(before, after)

    def test_unchanged_oversize_source_is_not_read_again(self) -> None:
        self.write_source(200, age=60)
        self.assertEqual(self.deposit()[0], "skipped-oversize")
        with mock.patch.object(
            ingest, "read_with_stable_check",
            side_effect=AssertionError("source was read again"),
        ):
            status, err = self.deposit()
        self.assertEqual(status, "skipped-oversize")
        self.assertEqual(err, "")

    def test_changed_oversize_source_is_checked_again(self) -> None:
        self.write_source(200, age=60)
        self.assertEqual(self.deposit()[0], "skipped-oversize")
        self.write_source(3, age=30)
        self.assertEqual(self.deposit()[0], "new")


if __name__ == "__main__":
    unittest.main()
