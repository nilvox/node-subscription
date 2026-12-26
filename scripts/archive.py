#!/usr/bin/env python3
"""Hourly raw source snapshots kept for two months (no dedupe, no testing)."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "raw"
RETENTION_DAYS = 60
TZ = dt.timezone(dt.timedelta(hours=8))


def local_now() -> dt.datetime:
    return dt.datetime.now(TZ)


def local_today() -> dt.date:
    return local_now().date()


def archive_day_dir(day: dt.date | None = None) -> Path:
    day = day or local_today()
    return RAW_DIR / f"{day:%Y-%m}" / f"{day:%d}"


def raw_filename(name: str, url: str = "") -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(name or "")).strip("-") or "source"
    path = str(url or "").split("?", 1)[0].lower()
    ext = ".yaml" if path.endswith((".yaml", ".yml")) else ".txt"
    return slug + ext


def new_staging_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="raw-snapshot-"))


def save_raw(staging_dir: Path, name: str, text: str, url: str = "") -> tuple[Path, int]:
    """Save the fetched response verbatim (UTF-8 text) into the staging dir."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    target = staging_dir / raw_filename(name, url)
    target.write_text(text, encoding="utf-8")
    return target, len(text.encode("utf-8"))


def _unique_path(day_dir: Path, base: str) -> Path:
    target = day_dir / f"{base}.tar.gz"
    n = 1
    while target.exists():
        target = day_dir / f"{base}-{n}.tar.gz"
        n += 1
    return target


def pack_snapshot(staging_dir: Path, day_dir: Path, index: dict, when: dt.datetime | None = None) -> Path:
    """Pack one hourly fetch into raw/YYYY-MM/DD/HHMMSS.tar.gz.

    The archive holds every source's raw response file plus _index.json.
    A new timestamped archive is written on every run; existing snapshots are never overwritten.
    """
    day_dir.mkdir(parents=True, exist_ok=True)
    when = when or local_now()
    (staging_dir / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    target = _unique_path(day_dir, when.strftime("%H%M%S"))
    with tarfile.open(target, "w:gz") as tar:
        for item in sorted(staging_dir.iterdir()):
            if item.is_file():
                tar.add(item, arcname=item.name)
    shutil.rmtree(staging_dir, ignore_errors=True)
    return target


def migrate_legacy_day(day_dir: Path) -> list[str]:
    """One-time migration: pack old loose files of a day into one archive."""
    if not day_dir.exists():
        return []
    plain = [p for p in day_dir.iterdir() if p.is_file() and not p.name.endswith(".tar.gz")]
    if not plain:
        return []
    index_file = day_dir / "_index.json"
    when = local_now()
    if index_file.exists():
        try:
            when = dt.datetime.fromtimestamp(index_file.stat().st_mtime, TZ)
        except Exception:
            pass
    target = _unique_path(day_dir, when.strftime("%H%M%S"))
    with tarfile.open(target, "w:gz") as tar:
        for item in sorted(plain):
            tar.add(item, arcname=item.name)
    for item in plain:
        item.unlink()
    return [str(target.relative_to(ROOT))]


def prune_archive(today: dt.date | None = None) -> list[str]:
    """Remove day folders older than RETENTION_DAYS (two months)."""
    today = today or local_today()
    cutoff = today - dt.timedelta(days=RETENTION_DAYS - 1)
    removed: list[str] = []
    if not RAW_DIR.exists():
        return removed
    for month_dir in sorted(RAW_DIR.iterdir()):
        if not month_dir.is_dir() or not re.fullmatch(r"\d{4}-\d{2}", month_dir.name):
            continue
        for day_dir in sorted(month_dir.iterdir()):
            if not day_dir.is_dir() or not re.fullmatch(r"\d{2}", day_dir.name):
                continue
            try:
                day = dt.date.fromisoformat(f"{month_dir.name}-{day_dir.name}")
            except ValueError:
                continue
            if day < cutoff:
                shutil.rmtree(day_dir)
                removed.append(str(day_dir.relative_to(ROOT)))
        try:
            if month_dir.is_dir() and not any(month_dir.iterdir()):
                month_dir.rmdir()
        except Exception:
            pass
    return removed
