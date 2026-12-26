#!/usr/bin/env python3
"""Hourly raw source snapshots as plain .txt files, kept for three days.

Each hourly fetch becomes one readable HHMMSS.txt file in raw/YYYY-MM/DD/.
All fetched source responses are included verbatim, separated by source headers.
If one hour exceeds GitHub's per-file limit, it is split into HHMMSS-partN.txt.
No dedupe, no testing and no protocol conversion is applied to this archive.
"""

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
RETENTION_DAYS = 3
TZ = dt.timezone(dt.timedelta(hours=8))
# Keep each plain-text part below GitHub's 100 MiB hard file limit.
MAX_PART_BYTES = 100 * 1024 * 1024 - 512 * 1024


def local_now() -> dt.datetime:
    return dt.datetime.now(TZ)


def local_today() -> dt.date:
    return local_now().date()


def archive_day_dir(day: dt.date | None = None) -> Path:
    day = day or local_today()
    return RAW_DIR / f"{day:%Y-%m}" / f"{day:%d}"


def raw_filename(name: str, url: str = "") -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(name or "")).strip("-") or "source"
    return slug + ".txt"


def new_staging_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="raw-snapshot-"))


def save_raw(staging_dir: Path, name: str, text: str, url: str = "") -> tuple[Path, int]:
    """Save the fetched response verbatim (UTF-8 text) into the staging dir."""
    staging_dir.mkdir(parents=True, exist_ok=True)
    target = staging_dir / raw_filename(name, url)
    target.write_text(text, encoding="utf-8")
    return target, len(text.encode("utf-8"))


def _source_block(number: int, total: int, name: str, url: str, raw: str, meta: dict | None = None) -> str:
    meta = meta or {}
    sep = "=" * 80
    header = (
        f"{sep}\nSOURCE {number}/{total}: {name}\n"
        f"URL: {url or '(unknown)'}\n"
        f"RAW_BYTES: {len(raw.encode('utf-8'))}\n"
        f"{sep}\n"
    )
    footer = f"\n{sep}\nEND SOURCE: {name}\n{sep}\n\n"
    return header + raw + footer


def _write_parts(day_dir: Path, base: str, blocks: list[str]) -> list[Path]:
    """Write blocks into one or more plain .txt files, never overwriting old snapshots."""
    day_dir.mkdir(parents=True, exist_ok=True)
    # Make a unique stem for this hourly snapshot if another run already used this second.
    stem = base
    n = 1
    while any(day_dir.glob(f"{stem}*.txt")):
        stem = f"{base}-{n}"
        n += 1

    parts: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for block in blocks:
        size = len(block.encode("utf-8"))
        if current and current_size + size > MAX_PART_BYTES:
            parts.append(current)
            current = []
            current_size = 0
        current.append(block)
        current_size += size
    if current:
        parts.append(current)

    targets: list[Path] = []
    for idx, part in enumerate(parts, 1):
        filename = f"{stem}.txt" if len(parts) == 1 else f"{stem}-part{idx}.txt"
        target = day_dir / filename
        target.write_text("".join(part), encoding="utf-8")
        targets.append(target)
    return targets


def pack_snapshot(staging_dir: Path, day_dir: Path, index: dict, when: dt.datetime | None = None) -> list[Path]:
    """Write one hourly fetch as readable HHMMSS.txt (all raw source responses inside)."""
    when = when or local_now()
    entries = index.get("sources") or []
    total = len(entries)
    blocks: list[str] = []
    for i, entry in enumerate(entries, 1):
        raw_name = str(entry.get("raw_file") or "")
        name = str(entry.get("name") or raw_name or f"source-{i}")
        url = str(entry.get("url") or "")
        raw_path = staging_dir / raw_name if raw_name else None
        if raw_path and raw_path.is_file():
            raw = raw_path.read_text(encoding="utf-8", errors="replace")
            blocks.append(_source_block(i, total, name, url, raw, entry))
        else:
            err = str(entry.get("error") or "")
            note = f"[FETCH FAILED: {err}]" if err else "[NO RAW CONTENT]"
            blocks.append(_source_block(i, total, name, url, note, entry))
    if not blocks:
        blocks.append(f"[EMPTY SNAPSHOT at {when.isoformat(timespec='seconds')}]\n")
    targets = _write_parts(day_dir, when.strftime("%H%M%S"), blocks)
    shutil.rmtree(staging_dir, ignore_errors=True)
    return targets


def migrate_legacy_day(day_dir: Path) -> list[str]:
    """Convert old *.tar.gz snapshots in this day folder into plain .txt snapshots."""
    if not day_dir.exists():
        return []
    created: list[str] = []
    for archive in sorted(day_dir.glob("*.tar.gz")):
        try:
            with tarfile.open(archive, "r:gz") as tar:
                members = [m for m in tar.getmembers() if m.isfile()]
                index_member = next((m for m in members if Path(m.name).name == "_index.json"), None)
                meta_by_file: dict[str, dict] = {}
                if index_member is not None:
                    f = tar.extractfile(index_member)
                    if f is not None:
                        try:
                            idx = json.loads(f.read().decode("utf-8", errors="replace"))
                            for entry in idx.get("sources") or []:
                                meta_by_file[str(entry.get("raw_file") or "")] = entry
                        except Exception:
                            meta_by_file = {}
                files = sorted(
                    [m for m in members if Path(m.name).name != "_index.json"],
                    key=lambda m: m.name,
                )
                total = len(files)
                blocks: list[str] = []
                for i, member in enumerate(files, 1):
                    f = tar.extractfile(member)
                    raw = f.read().decode("utf-8", errors="replace") if f is not None else ""
                    fname = Path(member.name).name
                    entry = meta_by_file.get(fname, {})
                    display_name = str(entry.get("name") or Path(fname).stem)
                    blocks.append(
                        _source_block(i, total, display_name, str(entry.get("url") or ""), raw, entry)
                    )
            if not blocks:
                blocks = [f"[LEGACY ARCHIVE: {archive.name}]\n"]
            base = archive.name[: -len(".tar.gz")]
            targets = _write_parts(day_dir, base, blocks)
            archive.unlink()
            created.extend(str(p.relative_to(ROOT)) for p in targets)
        except Exception:
            # Leave a damaged legacy archive alone instead of deleting it.
            continue
    return created


def migrate_all_legacy_days() -> list[str]:
    """Convert legacy *.tar.gz snapshots in every retained day folder to plain .txt."""
    created: list[str] = []
    if not RAW_DIR.exists():
        return created
    for month_dir in sorted(RAW_DIR.iterdir()):
        if not month_dir.is_dir() or not re.fullmatch(r"\d{4}-\d{2}", month_dir.name):
            continue
        for day_dir in sorted(month_dir.iterdir()):
            if not day_dir.is_dir() or not re.fullmatch(r"\d{2}", day_dir.name):
                continue
            created.extend(migrate_legacy_day(day_dir))
    return created


def prune_archive(today: dt.date | None = None) -> list[str]:
    """Remove day folders older than RETENTION_DAYS (three days)."""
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
