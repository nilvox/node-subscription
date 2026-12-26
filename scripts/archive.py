#!/usr/bin/env python3
"""Daily raw source snapshots kept for two months (no dedupe, no testing)."""

from __future__ import annotations

import datetime as dt
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "raw"
RETENTION_DAYS = 60
TZ = dt.timezone(dt.timedelta(hours=8))


def local_today() -> dt.date:
    return dt.datetime.now(TZ).date()


def archive_day_dir(day: dt.date | None = None) -> Path:
    day = day or local_today()
    return RAW_DIR / f"{day:%Y-%m}" / f"{day:%d}"


def raw_filename(name: str, url: str = "") -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(name or "")).strip("-") or "source"
    path = str(url or "").split("?", 1)[0].lower()
    ext = ".yaml" if path.endswith((".yaml", ".yml")) else ".txt"
    return slug + ext


def save_raw(day_dir: Path, name: str, text: str, url: str = "") -> tuple[Path, int]:
    """Save the fetched response verbatim (UTF-8 text) into the day directory."""
    day_dir.mkdir(parents=True, exist_ok=True)
    target = day_dir / raw_filename(name, url)
    target.write_text(text, encoding="utf-8")
    return target, len(text.encode("utf-8"))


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
