#!/usr/bin/env python3
"""Track source freshness and identify dead sources for removal."""

from __future__ import annotations

import datetime as dt
import re
import urllib.parse
from typing import Any, Callable

FAILURE_LIMIT = 6
SOURCE_STALE_DAYS = 7
REPO_STALE_DAYS = 14
FILE_STALE_DAYS = 14
REPO_CHECK_TTL_HOURS = 6
NO_SUCCESS_HOURS = 48
# A source file whose last commit is older than this is considered stale even if
# the repository itself has recent activity in unrelated files.
MIN_NODE_DROP_RATIO = 0.8
MIN_NODE_DROP_FLOOR = 10


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def check_repo_activity(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    now: dt.datetime,
    github_json: Callable[[str], Any],
) -> dict[str, Any]:
    """Cache GitHub repository activity metadata for REPO_CHECK_TTL_HOURS."""
    repo = str(source.get("repo") or "").strip()
    if not repo:
        return {}
    prev = prev or {}
    checked = parse_iso(prev.get("repo_checked_at"))
    if (
        checked
        and (now - checked).total_seconds() < REPO_CHECK_TTL_HOURS * 3600
        and prev.get("repo_pushed_at")
    ):
        return {
            "repo_checked_at": prev.get("repo_checked_at"),
            "repo_pushed_at": prev.get("repo_pushed_at"),
            "repo_archived": bool(prev.get("repo_archived")),
            "repo_disabled": bool(prev.get("repo_disabled")),
            "repo_check_error": prev.get("repo_check_error", ""),
        }
    try:
        meta = github_json(f"/repos/{repo}")
        if not isinstance(meta, dict):
            raise ValueError("unexpected GitHub response")
        return {
            "repo_checked_at": iso(now),
            "repo_pushed_at": str(meta.get("pushed_at") or ""),
            "repo_archived": bool(meta.get("archived")),
            "repo_disabled": bool(meta.get("disabled")),
            "repo_check_error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "repo_checked_at": prev.get("repo_checked_at", ""),
            "repo_pushed_at": prev.get("repo_pushed_at", ""),
            "repo_archived": bool(prev.get("repo_archived")),
            "repo_disabled": bool(prev.get("repo_disabled")),
            "repo_check_error": str(exc)[:160],
        }


def _raw_github_parts(url: str) -> tuple[str, str, str] | None:
    """Return (repo, branch, path) for a raw.githubusercontent.com URL."""
    match = re.match(
        r"https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$",
        str(url or "").strip(),
    )
    if not match:
        return None
    repo = f"{match.group(1)}/{match.group(2)}"
    branch = match.group(3)
    path = urllib.parse.unquote(match.group(4).split("?", 1)[0])
    return repo, branch, path


def check_file_activity(
    source: dict[str, Any],
    resolved_url: str,
    prev: dict[str, Any] | None,
    now: dt.datetime,
    github_json: Callable[[str], Any],
) -> dict[str, Any]:
    """Check the last commit date of the exact subscription file (cached for REPO_CHECK_TTL_HOURS).

    Repository-level pushed_at is not enough: an aggregator repo can be pushed every
    day while one of its exported subscription files has not changed for months.
    """
    prev = prev or {}
    parts = _raw_github_parts(resolved_url) or _raw_github_parts(str(source.get("url") or ""))
    if not parts:
        return {}
    repo, branch, path = parts
    if not repo or not path:
        return {}
    checked = parse_iso(prev.get("file_checked_at"))
    if (
        checked
        and (now - checked).total_seconds() < REPO_CHECK_TTL_HOURS * 3600
        and prev.get("file_last_commit_at")
        and prev.get("file_path") == path
    ):
        return {
            "file_checked_at": prev.get("file_checked_at"),
            "file_last_commit_at": prev.get("file_last_commit_at"),
            "file_path": path,
            "file_check_error": prev.get("file_check_error", ""),
        }
    try:
        commits = github_json(
            f"/repos/{repo}/commits?path={urllib.parse.quote(path)}&sha={urllib.parse.quote(branch)}&per_page=1"
        )
        if not isinstance(commits, list) or not commits:
            raise ValueError("no commits found for file path")
        last = str(commits[0].get("commit", {}).get("committer", {}).get("date") or "")
        if not last:
            raise ValueError("empty commit date")
        return {
            "file_checked_at": iso(now),
            "file_last_commit_at": last,
            "file_path": path,
            "file_check_error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "file_checked_at": prev.get("file_checked_at", ""),
            "file_last_commit_at": prev.get("file_last_commit_at", ""),
            "file_path": prev.get("file_path", path),
            "file_check_error": str(exc)[:160],
        }


def assess_source(
    stat: dict[str, Any],
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    now: dt.datetime,
    repo_info: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Update one source's state and return (state_entry, dead_reasons)."""
    prev = prev or {}
    entry: dict[str, Any] = dict(prev)
    name = str(stat.get("name") or source.get("name") or "source")
    entry.update(
        {
            "name": name,
            "url": stat.get("url") or source.get("url") or source.get("site") or "",
            "kind": stat.get("kind") or source.get("kind") or "",
        }
    )
    for key, value in (repo_info or {}).items():
        entry[key] = value

    ok = not stat.get("error") and int(stat.get("parsed") or 0) > 0
    if ok:
        entry["last_ok"] = iso(now)
        entry["consecutive_failures"] = 0
        entry["last_error"] = ""
        # Prefer the node-level fingerprint (sorted unique connection identities) over
        # the raw response hash: reordering, comments or whitespace-only edits no longer
        # look like fresh content.
        digest = str(stat.get("node_fingerprint") or stat.get("content_sha256") or "")
        if digest and digest != prev.get("hash"):
            entry["hash"] = digest
            entry["last_changed"] = iso(now)
        elif not entry.get("last_changed"):
            entry["last_changed"] = iso(now)
        entry["node_fingerprint"] = str(stat.get("node_fingerprint") or "")
        entry["parsed"] = int(stat.get("parsed") or 0)
    else:
        failures = int(prev.get("consecutive_failures") or 0) + 1
        entry["consecutive_failures"] = failures
        entry["last_error"] = str(stat.get("error") or "empty source")[:200]
        if not entry.get("last_ok"):
            entry["last_ok"] = ""
    # Clear stale check errors only when the corresponding check actually succeeded.
    if repo_info is not None:
        if "repo_check_error" in repo_info and not repo_info.get("repo_check_error"):
            entry["repo_check_error"] = ""
        if "file_check_error" in repo_info and not repo_info.get("file_check_error") and repo_info.get("file_last_commit_at"):
            entry["file_check_error"] = ""
    entry["last_checked"] = iso(now)

    reasons: list[str] = []
    if entry.get("repo_archived"):
        reasons.append("github repo archived")
    if entry.get("repo_disabled"):
        reasons.append("github repo disabled")
    pushed = parse_iso(entry.get("repo_pushed_at"))
    if pushed and (now - pushed).total_seconds() > REPO_STALE_DAYS * 86400:
        reasons.append(f"github repo not pushed for more than {REPO_STALE_DAYS} days")
    file_last = parse_iso(entry.get("file_last_commit_at"))
    if file_last and (now - file_last).total_seconds() > FILE_STALE_DAYS * 86400:
        reasons.append(f"source file not updated for more than {FILE_STALE_DAYS} days")
    if not ok:
        if int(entry.get("consecutive_failures") or 0) >= FAILURE_LIMIT:
            reasons.append(f"{entry['consecutive_failures']} consecutive fetch failures")
        last_ok = parse_iso(entry.get("last_ok"))
        if last_ok and (now - last_ok).total_seconds() > NO_SUCCESS_HOURS * 3600:
            reasons.append(f"no successful fetch for {NO_SUCCESS_HOURS} hours")
    else:
        last_changed = parse_iso(entry.get("last_changed"))
        if last_changed and (now - last_changed).total_seconds() > SOURCE_STALE_DAYS * 86400:
            reasons.append(f"content unchanged for more than {SOURCE_STALE_DAYS} days")
        prev_parsed = int(prev.get("parsed") or 0)
        cur_parsed = int(entry.get("parsed") or 0)
        if prev_parsed >= MIN_NODE_DROP_FLOOR * 2 and cur_parsed < prev_parsed * (1 - MIN_NODE_DROP_RATIO):
            # keep as warning signal only when the source stops producing nodes
            if cur_parsed == 0:
                reasons.append("source returned zero parseable nodes")
    entry["status"] = "dead" if reasons else "active"
    entry["reasons"] = reasons
    return entry, reasons
