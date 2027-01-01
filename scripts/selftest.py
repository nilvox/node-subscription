#!/usr/bin/env python3
"""Offline unit tests for node-subscription scripts (no network required)."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import update  # noqa: E402
from source_health import FILE_STALE_DAYS, assess_source, check_file_activity  # noqa: E402


class SourceHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = dt.datetime(2027, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
        self.source = {"name": "demo", "repo": "owner/repo", "url": "https://raw.githubusercontent.com/owner/repo/main/sub.txt"}

    def _stat(self, nodes: int = 20, fp: str = "fp-1", sha: str = "raw-1") -> dict:
        return {"name": "demo", "url": self.source["url"], "parsed": nodes, "node_fingerprint": fp, "content_sha256": sha, "error": ""}

    def test_github_latest_uses_natural_sort(self) -> None:
        original = update.github_json
        update.github_json = lambda path: [
            {"name": "clash9.yml", "type": "file"},
            {"name": "clash10.yml", "type": "file"},
            {"name": "clash2.yml", "type": "file"},
        ]
        try:
            resolved = update.resolve_source_url({"name": "d", "repo": "o/r", "branch": "main", "pattern": r"clash\d+\.yml", "github_latest": True})
            self.assertTrue(resolved.endswith("/clash10.yml"), resolved)
        finally:
            update.github_json = original

    def test_stale_file_marks_source_dead_even_if_repo_is_recent(self) -> None:
        repo_info = {
            "repo_checked_at": "2027-01-01T08:00:00Z",
            "repo_pushed_at": "2027-01-01T07:00:00Z",
            "repo_archived": False,
            "repo_disabled": False,
            "repo_check_error": "",
            "file_checked_at": "2027-01-01T08:00:00Z",
            "file_last_commit_at": "2026-12-01T00:00:00Z",
            "file_path": "sub.txt",
            "file_check_error": "",
        }
        entry, reasons = assess_source(self._stat(), self.source, {"parsed": 20}, self.now, repo_info)
        self.assertEqual(entry["status"], "dead")
        self.assertTrue(any("source file not updated" in r for r in reasons), reasons)
        self.assertGreater(FILE_STALE_DAYS, 7)

    def test_formatting_only_change_keeps_last_changed(self) -> None:
        prev = {"hash": "fp-1", "last_changed": "2026-12-20T00:00:00Z", "parsed": 20}
        entry, reasons = assess_source(self._stat(fp="fp-1", sha="raw-NEW"), self.source, prev, self.now)
        self.assertEqual(entry["last_changed"], "2026-12-20T00:00:00Z")
        self.assertEqual(entry["hash"], "fp-1")
        self.assertIn(entry["status"], {"active", "dead"})

    def test_node_change_updates_last_changed(self) -> None:
        prev = {"hash": "fp-1", "last_changed": "2026-12-20T00:00:00Z", "parsed": 20}
        entry, _ = assess_source(self._stat(fp="fp-2"), self.source, prev, self.now)
        self.assertEqual(entry["last_changed"], "2027-01-01T08:00:00Z")
        self.assertEqual(entry["hash"], "fp-2")

    def test_repo_check_error_clears_on_success(self) -> None:
        prev = {"repo_check_error": "rate limited", "consecutive_failures": 0, "last_error": ""}
        repo_info = {"repo_checked_at": "2027-01-01T08:00:00Z", "repo_pushed_at": "2027-01-01T07:00:00Z", "repo_archived": False, "repo_disabled": False, "repo_check_error": ""}
        entry, _ = assess_source(self._stat(), self.source, prev, self.now, repo_info)
        self.assertEqual(entry.get("repo_check_error"), "")

    def test_check_file_activity_parses_raw_url_and_caches(self) -> None:
        calls: list[str] = []

        def fake_json(path: str):
            calls.append(path)
            return [{"commit": {"committer": {"date": "2026-12-31T10:00:00Z"}}}]

        meta = check_file_activity(self.source, self.source["url"], {}, self.now, fake_json)
        self.assertEqual(meta["file_last_commit_at"], "2026-12-31T10:00:00Z")
        self.assertEqual(meta["file_path"], "sub.txt")
        self.assertIn("/repos/owner/repo/commits?path=sub.txt&sha=main", calls[0])
        meta2 = check_file_activity(self.source, self.source["url"], meta, self.now, fake_json)
        self.assertEqual(len(calls), 1)
        self.assertEqual(meta2["file_last_commit_at"], "2026-12-31T10:00:00Z")


if __name__ == "__main__":
    unittest.main(verbosity=2)
