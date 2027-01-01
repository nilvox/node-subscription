#!/usr/bin/env python3
"""Fetch public free-node sources, validate every proxy with mihomo and publish subscriptions."""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import html as html_lib
import datetime as dt
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zlib
import ipaddress
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
SOURCES_FILE = ROOT / "sources.json"

MAX_FETCH_BYTES = 16 * 1024 * 1024
FETCH_TIMEOUT = 25
MAX_PER_SOURCE = 250
SAMPLE_SIZE = int(os.environ.get("SAMPLE_SIZE", "1500"))
MAX_OUTPUT = int(os.environ.get("MAX_OUTPUT", "3000"))
HISTORY_MAX = int(os.environ.get("HISTORY_MAX", "3000"))
MIN_SOURCES = int(os.environ.get("MIN_SOURCES", "140"))
CANDIDATES_FILE = ROOT / "sources-candidates.json"
HISTORY_FILE = DIST / "validated-history.json"
FETCH_CONCURRENCY = 20
BATCH_SIZE = 150
TEST_CONCURRENCY = 80
TEST_TIMEOUT_MS = 5000
TEST_URLS = [
    "https://www.gstatic.com/generate_204",
    "https://cp.cloudflare.com/generate_204",
]
# Client/protocol capability matrix. A subscription must only contain protocols
# that the named client/core can actually parse.
V2RAY_TYPES = {"ss", "vmess", "vless", "trojan"}
CLASH_TYPES = {"ss", "vmess", "vless", "trojan", "hysteria2", "tuic", "anytls"}
SINGBOX_TYPES = {"ss", "vmess", "vless", "trojan", "hysteria2", "tuic", "anytls"}
PROTOCOL_FILES = {
    "ss": "shadowsocks.txt",
    "vmess": "vmess.txt",
    "vless": "vless.txt",
    "trojan": "trojan.txt",
    "hysteria2": "hysteria2.txt",
    "tuic": "tuic.txt",
    "anytls": "anytls.txt",
}
BASE_URL = "https://nilvox.github.io/node-subscription"
RESERVED_NAMES = {
    "DIRECT",
    "REJECT",
    "REJECT-DROP",
    "PASS",
    "COMPATIBLE",
    "GLOBAL",
    "🚀 节点选择",
    "♻️ 自动选择",
}

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nodes import (  # noqa: E402
    clash_proxy,
    dedupe_key,
    extract_nodes,
    make_unique_name,
    parse_uri_line,
    proxy_to_uri,
)
from dedupe import dedupe_nodes  # noqa: E402
from country import assign_display_names  # noqa: E402
from archive import (  # noqa: E402
    RETENTION_DAYS,
    archive_day_dir,
    migrate_all_legacy_days,
    new_staging_dir,
    pack_snapshot,
    prune_archive,
    save_raw,
)
from singbox import build_singbox_config  # noqa: E402
from unchecked import build_unchecked_outputs  # noqa: E402
from source_health import (  # noqa: E402
    FILE_STALE_DAYS,
    assess_source,
    check_file_activity,
    check_repo_activity,
    now_utc,
)

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 node-subscription/1.0"
)


def log(message: str) -> None:
    print(message, flush=True)


def github_json(path: str) -> Any:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "node-subscription/1.0",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request("https://api.github.com" + path, headers=headers)
    with OPENER.open(request, timeout=30) as response:
        return json.loads(response.read(8 * 1024 * 1024))


_PAGE_CACHE: dict[str, tuple[float, str]] = {}


def fetch_page_cached(url: str, ttl: int = 300) -> str:
    """Fetch an HTML/index page once per process (short TTL) for website_daily sources."""
    now = time.time()
    cached = _PAGE_CACHE.get(url)
    if cached and now - cached[0] < ttl:
        return cached[1]
    text = fetch_text(url)
    _PAGE_CACHE[url] = (now, text)
    return text


def _date_key(url: str) -> str:
    match = re.search(r"(20\d{2})[-/]?(\d{2})[-/]?(\d{2})", url)
    return f"{match.group(1)}{match.group(2)}{match.group(3)}" if match else ""


def resolve_source_url(source: dict[str, Any]) -> str:
    """Resolve dynamic article/subscription links and github_latest files."""
    if source.get("kind") == "website_daily":
        index_url = str(source.get("site") or source.get("article_index") or "").strip()
        article_pattern = str(source.get("article_pattern") or "")
        subscription_pattern = str(source.get("subscription_pattern") or "")
        if not index_url or not subscription_pattern:
            raise ValueError("website_daily source needs site and subscription_pattern")
        page = fetch_page_cached(index_url)
        hrefs = re.findall(r"""href\s*=\s*["']([^"']+)["']""", page, re.I)
        candidates: list[str] = []
        for href in hrefs:
            full = urllib.parse.urljoin(index_url, html_lib.unescape(href))
            if full == index_url:
                continue
            if article_pattern and not re.search(article_pattern, full):
                continue
            if full not in candidates:
                candidates.append(full)
        candidates.sort(key=lambda u: (_date_key(u), u), reverse=True)
        for article_url in candidates[:6]:
            try:
                article_html = fetch_page_cached(article_url)
            except Exception:
                continue
            match = re.search(subscription_pattern, article_html)
            if match:
                return html_lib.unescape(match.group(0)).strip()
        raise ValueError("website_daily: no subscription link found in recent articles")
    url = source.get("url")
    if url:
        return str(url)
    repo = source.get("repo")
    pattern = source.get("pattern") or r".*"
    branch = source.get("branch") or "main"
    if not repo:
        return ""
    items = github_json(f"/repos/{repo}/contents?ref={urllib.parse.quote(branch)}")
    if not isinstance(items, list):
        return ""
    names = [
        str(item.get("name") or "")
        for item in items
        if isinstance(item, dict)
        and item.get("type") == "file"
        and re.fullmatch(pattern, str(item.get("name") or ""))
    ]
    if not names:
        return ""
    def _natural_key(value: str) -> list[Any]:
        return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", value)]

    latest = max(names, key=_natural_key)
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{urllib.parse.quote(latest)}"


def fetch_text(url: str, attempts: int = 2) -> str:
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "*/*",
                    "Cache-Control": "no-cache",
                },
            )
            with OPENER.open(request, timeout=FETCH_TIMEOUT) as response:
                data = response.read(MAX_FETCH_BYTES + 1)
            if len(data) > MAX_FETCH_BYTES:
                raise ValueError(f"file exceeds {MAX_FETCH_BYTES} bytes")
            return data.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt + 1 < attempts:
                delay = 2.0 + attempt * 3.0
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 429, 500, 502, 503, 504):
                    delay = 4.0 + attempt * 4.0
                time.sleep(delay)
    raise RuntimeError(str(last_error) if last_error else "fetch failed")


def process_source(source: dict[str, Any], archive_dir: Path | None = None) -> dict[str, Any]:
    name = str(source.get("name") or source.get("url") or source.get("repo") or "source")
    stat: dict[str, Any] = {
        "name": name,
        "parsed": 0,
        "nodes": [],
        "error": "",
        "kind": source.get("kind") or ("github" if source.get("repo") else "url"),
        "repo": source.get("repo", ""),
        "site": source.get("site", ""),
    }
    try:
        url = resolve_source_url(source)
        if not url:
            raise ValueError("no source url")
        stat["url"] = url
        text = fetch_text(url)
        stat["content_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if archive_dir is not None:
            try:
                raw_path, raw_bytes = save_raw(archive_dir, name, text, url)
                stat["raw_file"] = raw_path.name
                stat["raw_bytes"] = raw_bytes
            except Exception as archive_exc:  # noqa: BLE001
                stat["archive_error"] = str(archive_exc)[:160]
        nodes = extract_nodes(text, name)
        stat["parsed"] = len(nodes)
        # Node-level fingerprint: ignores formatting/reorder/comment-only changes so the
        # "content unchanged" freshness rule reflects the actual node set.
        try:
            fingerprints = sorted(dedupe_key(node) for node in nodes)
            stat["node_fingerprint"] = hashlib.sha256("\n".join(fingerprints).encode("utf-8")).hexdigest() if fingerprints else ""
        except Exception:  # noqa: BLE001
            stat["node_fingerprint"] = ""
        cap = int(source.get("max_nodes") or MAX_PER_SOURCE)
        if len(nodes) > cap:
            rnd = random.Random(20261226 + (zlib.crc32(name.encode("utf-8")) & 0xFFFF))
            rnd.shuffle(nodes)
            nodes = nodes[:cap]
        stat["nodes"] = nodes
    except Exception as exc:  # noqa: BLE001
        stat["error"] = str(exc)[:240]
    return stat


def is_public_server(host: str) -> bool:
    host = str(host or "").strip().strip("[]").lower()
    if not host or host in {"localhost", "localhost.localdomain"}:
        return False
    if host.endswith((".local", ".lan", ".internal", ".localhost")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Domain name: require at least one dot (IDN-free public-looking domain).
        return "." in host and not host.endswith(".") and " " not in host
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def proxy_summary(nodes: list[dict[str, Any]]) -> str:
    from collections import Counter

    counts = Counter(str(n.get("type")) for n in nodes)
    return ", ".join(f"{k}:{v}" for k, v in counts.most_common())


class MihomoTester:
    def __init__(self, binary: str):
        self.binary = binary
        self.tmp = Path(tempfile.mkdtemp(prefix="node-sub-"))
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.proc: subprocess.Popen[bytes] | None = None
        self.port = 19090
        self.log_path = self.tmp / "mihomo.log"

    def _api(self, path: str, timeout: float = 2.0) -> Any:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        with OPENER.open(request, timeout=timeout) as response:
            body = response.read()
        return json.loads(body) if body else None

    def _start(self, proxies: list[dict[str, Any]], index: int) -> bool:
        self.port = 19090 + (index % 200)
        config = {
            "log-level": "warning",
            "external-controller": f"127.0.0.1:{self.port}",
            "secret": "",
            "proxies": [clash_proxy(p) for p in proxies],
            "rules": ["MATCH,DIRECT"],
        }
        cfg = self.tmp / f"config-{index}.yaml"
        import yaml

        cfg.write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=100000),
            encoding="utf-8",
        )
        self.log_path = self.tmp / f"mihomo-{index}.log"
        log_fh = open(self.log_path, "wb")
        try:
            self.proc = subprocess.Popen(
                [self.binary, "-d", str(self.home), "-f", str(cfg)],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )
        finally:
            log_fh.close()
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            try:
                self._api("/version", timeout=1.0)
                return True
            except Exception:  # noqa: BLE001
                time.sleep(0.15)
        return False

    def _stop(self) -> None:
        proc = self.proc
        self.proc = None
        if not proc:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass

    def log_tail(self, lines: int = 4) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
            return " | ".join(text.strip().splitlines()[-lines:])[:320]
        except Exception:  # noqa: BLE001
            return ""

    def test_one(self, proxy: dict[str, Any]) -> dict[str, Any] | None:
        name = str(proxy.get("name") or "")
        quoted = urllib.parse.quote(name, safe="")
        best: int | None = None
        for url in TEST_URLS:
            query = urllib.parse.urlencode({"timeout": TEST_TIMEOUT_MS, "url": url})
            try:
                data = self._api(f"/proxies/{quoted}/delay?{query}", timeout=TEST_TIMEOUT_MS / 1000 + 2.5)
                delay = int((data or {}).get("delay") or 0)
                if delay > 0 and (best is None or delay < best):
                    best = delay
            except Exception:  # noqa: BLE001
                continue
        if best is None:
            return None
        return {"delay": best, "url": TEST_URLS[0]}

    def _test_started(self, proxies: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
        results: list[tuple[dict[str, Any], int]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=TEST_CONCURRENCY) as pool:
            futures = {pool.submit(self.test_one, p): p for p in proxies}
            for future in concurrent.futures.as_completed(futures):
                proxy = futures[future]
                try:
                    outcome = future.result()
                except Exception:  # noqa: BLE001
                    outcome = None
                if outcome:
                    results.append((proxy, int(outcome["delay"])))
        return results

    def validate_group(self, proxies: list[dict[str, Any]], index: int) -> list[tuple[dict[str, Any], int]]:
        if not proxies:
            return []
        if not self._start(proxies, index):
            tail = self.log_tail()
            self._stop()
            if len(proxies) == 1:
                log(f"  drop invalid proxy {proxies[0].get('name')!r}: {tail}")
                return []
            midpoint = len(proxies) // 2
            log(f"  config rejected for batch of {len(proxies)}; splitting ({tail})")
            return self.validate_group(proxies[:midpoint], index + 1) + self.validate_group(
                proxies[midpoint:], index + 1
            )
        try:
            return self._test_started(proxies)
        finally:
            self._stop()

    def smoke_test(self) -> bool:
        if not self._start([], 0):
            log("mihomo smoke test failed: " + self.log_tail())
            self._stop()
            return False
        self._stop()
        return True

    def close(self) -> None:
        self._stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


def main() -> int:
    mihomo = "/tmp/mihomo"
    if "--mihomo" in sys.argv:
        mihomo = sys.argv[sys.argv.index("--mihomo") + 1]
    dry = "--dry-run" in sys.argv
    pool_only = "--pool-only" in sys.argv
    validate_pool = "--validate-pool" in sys.argv

    sources = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    stats: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    pool_meta: dict[str, Any] = {}
    archive_summary: dict[str, Any] = {}
    dead_sources: list[dict[str, Any]] = []
    health_entries: dict[str, dict[str, Any]] = {}
    health_now = now_utc()
    if validate_pool:
        pool_path = DIST / "all.yaml"
        if not pool_path.exists():
            log(f"FATAL: stored deduped pool not found: {pool_path}")
            return 4
        nodes = extract_nodes(pool_path.read_text(encoding="utf-8"))
        meta_path = DIST / "pool-stats.json"
        if meta_path.exists():
            try:
                pool_meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                pool_meta = {}
        sources_total = int(pool_meta.get("sources") or len(sources))
        sources_ok = int(pool_meta.get("sources_ok") or sources_total)
        sources_checked_count = int(pool_meta.get("sources_checked") or sources_total)
        sources_removed_count = int(pool_meta.get("sources_removed") or 0)
        log(f"loaded stored deduped pool: {len(nodes)} nodes from {pool_path}")
    else:
        log(f"loading {len(sources)} sources...")
        source_by_name = {str(source.get("name") or ""): source for source in sources}
        prev_sources: dict[str, Any] = {}
        if not dry:
            state_path = DIST / "source-state.json"
            if state_path.exists():
                try:
                    prev_sources = json.loads(state_path.read_text(encoding="utf-8")).get("sources") or {}
                except Exception:
                    prev_sources = {}
        repo_meta_by_name: dict[str, dict[str, Any]] = {}
        if not dry:
            repo_sources = [
                (name, source)
                for name, source in source_by_name.items()
                if source.get("repo")
            ]
            if repo_sources:
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as repo_pool:
                    repo_futures = {
                        repo_pool.submit(
                            check_repo_activity,
                            source,
                            prev_sources.get(name),
                            health_now,
                            github_json,
                        ): name
                        for name, source in repo_sources
                    }
                    for future in concurrent.futures.as_completed(repo_futures):
                        name = repo_futures[future]
                        try:
                            repo_meta_by_name[name] = future.result()
                        except Exception as exc:  # noqa: BLE001
                            log(f"  [health] {name}: repo check skipped: {str(exc)[:100]}")
        archive_dir = archive_day_dir() if not dry else None
        staging_dir = new_staging_dir() if archive_dir is not None else None
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=FETCH_CONCURRENCY) as pool:
                futures = [pool.submit(process_source, source, staging_dir) for source in sources]
                for future in concurrent.futures.as_completed(futures):
                    stat = future.result()
                    label = stat.get("name")
                    if stat.get("error"):
                        log(f"  [ERR] {label}: {stat['error']}")
                    else:
                        log(f"  [OK]  {label}: parsed {stat['parsed']} -> {stat['nodes'] and len(stat['nodes']) or 0} kept")
                    stat_nodes = stat.get("nodes") or []
                    is_dead = False
                    if not dry:
                        source = source_by_name.get(str(label) or "", {})
                        try:
                            file_meta = check_file_activity(
                                source,
                                str(stat.get("url") or ""),
                                prev_sources.get(str(label) or ""),
                                health_now,
                                github_json,
                            )
                            if file_meta:
                                repo_meta_by_name.setdefault(str(label) or "", {}).update(file_meta)
                        except Exception as exc:  # noqa: BLE001
                            log(f"  [health] {label}: file check skipped: {str(exc)[:100]}")
                        entry, reasons = assess_source(
                            stat,
                            source,
                            prev_sources.get(str(label) or ""),
                            health_now,
                            repo_meta_by_name.get(str(label) or ""),
                        )
                        health_entries[str(label) or ""] = entry
                        stat["health"] = {"status": entry.get("status"), "reasons": reasons}
                        if reasons:
                            is_dead = True
                            reason_text = "; ".join(str(r) for r in reasons)
                            dead_sources.append(
                                {
                                    "name": label,
                                    "url": stat.get("url", ""),
                                    "error": stat.get("error", ""),
                                    "parsed": stat.get("parsed", 0),
                                    "reasons": reasons,
                                    "removed_at": health_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                }
                            )
                            stat["dead_reason"] = reason_text
                            log(f"  [DEAD] {label}: {reason_text}")
                    stats.append({k: v for k, v in stat.items() if k != "nodes"})
                    if not is_dead:
                        nodes.extend(stat_nodes)

            if archive_dir is not None:
                archive_dir.mkdir(parents=True, exist_ok=True)
                removed_days = prune_archive()
                migrated = migrate_all_legacy_days()
                run_at = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
                archive_index = {
                    "date": f"{archive_dir.parent.name}-{archive_dir.name}",
                    "run_at": run_at.isoformat(timespec="seconds"),
                    "timezone": "UTC+8",
                    "retention_days": RETENTION_DAYS,
                    "sources": [
                        {
                            "name": s.get("name"),
                            "url": s.get("url", ""),
                            "raw_file": s.get("raw_file", ""),
                            "raw_bytes": s.get("raw_bytes", 0),
                            "parsed": s.get("parsed", 0),
                            "error": s.get("error", ""),
                        }
                        for s in sorted(stats, key=lambda x: str(x.get("name")))
                    ],
                }
                snapshot_paths = pack_snapshot(staging_dir, archive_dir, archive_index, when=run_at)
                snapshots_today = len(list(archive_dir.glob("*.txt")))
                archive_summary = {
                    "day_dir": str(archive_dir.relative_to(ROOT)),
                    "retention_days": RETENTION_DAYS,
                    "format": "txt",
                    "snapshots_today": snapshots_today,
                    "last_snapshot": str(snapshot_paths[-1].relative_to(ROOT)) if snapshot_paths else "",
                    "snapshot_parts": len(snapshot_paths),
                    "files": sum(1 for s in stats if s.get("raw_file")),
                    "bytes": sum(int(s.get("raw_bytes") or 0) for s in stats),
                }
                log(
                    f"hourly raw snapshot saved: {archive_summary['files']} source files, "
                    f"{archive_summary['bytes']} raw bytes -> "
                    + ", ".join(str(p.relative_to(ROOT)) for p in snapshot_paths)
                    + f" (today txt files: {snapshots_today})"
                    + (f"; migrated {len(migrated)} legacy snapshot(s) to txt" if migrated else "")
                    + (f"; pruned {len(removed_days)} old day dirs" if removed_days else "")
                )
        finally:
            if staging_dir is not None and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        if dry:
            log(f"parsed total {len(nodes)}; sample: {proxy_summary(nodes)}")
            return 0
        if dead_sources:
            dead_names = {str(item.get("name") or "") for item in dead_sources}
            sources = [source for source in sources if str(source.get("name") or "") not in dead_names]
            SOURCES_FILE.write_text(
                json.dumps(sources, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            log(f"removed {len(dead_sources)} dead/stale sources; {len(sources)} active sources remain")
        if len(sources) < MIN_SOURCES and CANDIDATES_FILE.exists():
            try:
                candidates = json.loads(CANDIDATES_FILE.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                candidates = []
            if not isinstance(candidates, list):
                candidates = []
            existing_repos = {str(item.get("repo") or "").lower() for item in sources if item.get("repo")}
            promoted: list[dict[str, Any]] = []
            remaining: list[dict[str, Any]] = []
            for candidate in candidates:
                repo_key = str(candidate.get("repo") or "").lower()
                if len(sources) < MIN_SOURCES and repo_key and repo_key not in existing_repos:
                    sources.append(candidate)
                    existing_repos.add(repo_key)
                    promoted.append(candidate)
                else:
                    remaining.append(candidate)
            if promoted:
                SOURCES_FILE.write_text(json.dumps(sources, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                CANDIDATES_FILE.write_text(json.dumps(remaining, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                log(f"promoted {len(promoted)} validated candidates to fill the source pool ({len(sources)} sources); they are fetched next run")
        DIST.mkdir(parents=True, exist_ok=True)
        removed_path = DIST / "sources-removed.json"
        removed_by_name: dict[str, Any] = {}
        if removed_path.exists():
            try:
                previous_removed = json.loads(removed_path.read_text(encoding="utf-8"))
                for item in previous_removed.get("sources") or []:
                    if isinstance(item, dict) and item.get("name"):
                        removed_by_name[str(item["name"])] = item
            except Exception:
                removed_by_name = {}
        for item in dead_sources:
            removed_by_name[str(item.get("name") or "")] = item
        (removed_path).write_text(
            json.dumps(
                {
                    "updated_at": health_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "count": len(removed_by_name),
                    "sources": [removed_by_name[key] for key in sorted(removed_by_name)],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (DIST / "source-state.json").write_text(
            json.dumps(
                {
                    "updated_at": health_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "policy": {
                        "consecutive_failures_to_remove": 6,
                        "no_success_hours_to_remove": 48,
                        "unchanged_days_to_remove": 7,
                        "github_repo_pushed_days_to_remove": 14,
                        "source_file_commit_days_to_remove": FILE_STALE_DAYS,
                    },
                    "sources": health_entries,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        sources_total = len(sources)
        sources_ok = sum(
            1
            for s in stats
            if not s.get("error") and (s.get("health") or {}).get("status") == "active"
        )
        sources_checked_count = len(stats)
        sources_removed_count = len(dead_sources)

    # Global dedupe: first occurrence wins; exact duplicate proxy configs are removed.
    public_nodes = [node for node in nodes if is_public_server(str(node.get("server") or ""))]
    deduped, duplicate_groups = dedupe_nodes(public_nodes)
    if validate_pool:
        duplicates_removed = int(pool_meta.get("duplicates_removed") or (len(public_nodes) - len(deduped)))
        duplicate_group_count = int(pool_meta.get("duplicate_groups") or len(duplicate_groups))
    else:
        duplicates_removed = len(public_nodes) - len(deduped)
        duplicate_group_count = len(duplicate_groups)
    log(
        f"unique candidates: {len(deduped)} "
        f"(removed {duplicates_removed} duplicate configs in {duplicate_group_count} groups; "
        f"{proxy_summary(deduped)})"
    )

    if not validate_pool:
        # Persist the complete deduplicated pool BEFORE any validation.
        DIST.mkdir(parents=True, exist_ok=True)
        pool_used = set(RESERVED_NAMES)
        pool_proxies: list[dict[str, Any]] = []
        pool_named: list[dict[str, Any]] = []
        for node in deduped:
            item = dict(node)
            item["name"] = make_unique_name(item.get("name"), pool_used)
            pool_named.append(item)
            pool_proxies.append(clash_proxy(item))
        (DIST / "all.yaml").write_text(
            yaml.safe_dump({"proxies": pool_proxies}, allow_unicode=True, sort_keys=False, width=100000),
            encoding="utf-8",
        )
        now_pool = dt.datetime.now(dt.timezone.utc)
        pool_payload = {
            "updated_at": now_pool.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "updated_local": (now_pool + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S +08:00"),
            "sources": len(sources),
            "sources_ok": sources_ok,
            "sources_checked": sources_checked_count,
            "sources_removed": sources_removed_count,
            "candidates": len(deduped),
            "duplicates_removed": duplicates_removed,
            "duplicate_groups": duplicate_group_count,
            "pool_file": "all.yaml",
            "pool_note": "Complete deduplicated candidate pool saved before sampling/validation; not a tested subscription.",
            "source_status": sorted(stats, key=lambda s: str(s.get("name"))),
            "raw_archive": archive_summary,
        }
        (DIST / "pool-stats.json").write_text(
            json.dumps(pool_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        log(f"saved complete deduped pool: {len(deduped)} unique nodes -> dist/all.yaml")
        unchecked_manifest = build_unchecked_outputs(pool_named, DIST)
        log(
            "unchecked client outputs: "
            + ", ".join(
                f"{k}={v.get('count')} ({v.get('file')})"
                for k, v in unchecked_manifest.get("clients", {}).items()
            )
        )
        if pool_only:
            log("DONE: pool-only mode; validation and published subscriptions left untouched")
            return 0

    # Validation coverage: re-validate nodes that passed before (kept fresh each run), then
    # rotate through the rest of the pool so every candidate is covered over multiple runs.
    # Passed nodes are persisted in dist/validated-history.json.
    history_nodes: dict[str, Any] = {}
    history_cursor = 0
    if HISTORY_FILE.exists():
        try:
            hist_doc = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            history_nodes = hist_doc.get("nodes") or {}
            history_cursor = int(hist_doc.get("cursor") or 0)
        except Exception:  # noqa: BLE001
            history_nodes, history_cursor = {}, 0
    pool_by_key: dict[str, dict[str, Any]] = {}
    pool_order: list[str] = []
    for node in deduped:
        try:
            key = dedupe_key(node)
        except Exception:  # noqa: BLE001
            continue
        if key and key not in pool_by_key:
            pool_by_key[key] = node
            pool_order.append(key)
    targets: list[dict[str, Any]] = []
    target_keys: set[str] = set()
    for key in sorted(history_nodes.keys()):
        node = pool_by_key.get(key)
        if node is None:
            continue
        if len(targets) >= HISTORY_MAX:
            break
        targets.append(node)
        target_keys.add(key)
    history_target_count = len(targets)
    unseen = [key for key in pool_order if key not in target_keys]
    if unseen:
        fresh_keys = [key for key in unseen if key not in history_nodes]
        order = fresh_keys + [key for key in unseen if key in history_nodes]
        start = history_cursor % len(order)
        rotated = order[start:] + order[:start]
        take = rotated[: max(0, SAMPLE_SIZE)]
        for key in take:
            targets.append(pool_by_key[key])
            target_keys.add(key)
        history_cursor = (start + len(take)) % max(1, len(order))
    sampled = targets
    sample_seed = f"history:{len(history_nodes)};cursor:{history_cursor};targets:{len(sampled)}"
    log(
        f"validation targets: {len(sampled)} of {len(deduped)} unique candidates "
        f"(from history {history_target_count}, rotating {len(sampled) - history_target_count})"
    )

    # Unique, safe display names (reserved Clash names are skipped).
    used = set(RESERVED_NAMES)
    for node in sampled:
        node["name"] = make_unique_name(node.get("name"), used)

    tester = MihomoTester(mihomo)
    try:
        if not tester.smoke_test():
            log("FATAL: mihomo cannot start with an empty config")
            return 2
        valid: list[tuple[dict[str, Any], int]] = []
        total = len(sampled)
        for batch_index, start in enumerate(range(0, total, BATCH_SIZE)):
            batch = sampled[start : start + BATCH_SIZE]
            log(f"testing batch {batch_index + 1}/{(total + BATCH_SIZE - 1) // BATCH_SIZE} ({len(batch)} nodes)...")
            result = tester.validate_group(batch, batch_index + 1)
            valid.extend(result)
            log(f"  valid in batch: {len(result)}")
    finally:
        tester.close()

    # Persist validation history: passed nodes stay in the rotation; failures are
    # dropped after 2 misses; entries no longer in the pool are pruned.
    valid_delay: dict[str, int] = {}
    for proxy, delay in valid:
        try:
            valid_delay[dedupe_key(proxy)] = int(delay)
        except Exception:  # noqa: BLE001
            continue
    history_now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_history: dict[str, Any] = {}
    for key in target_keys:
        node = pool_by_key.get(key)
        if node is None:
            continue
        rec = history_nodes.get(key) if isinstance(history_nodes.get(key), dict) else {}
        if key in valid_delay:
            new_history[key] = {
                "proxy": node,
                "delay": valid_delay[key],
                "validated_at": history_now,
                "hits": int(rec.get("hits") or 0) + 1,
                "misses": 0,
            }
        elif rec:
            misses = int(rec.get("misses") or 0) + 1
            if misses < 2 and rec.get("proxy"):
                new_history[key] = {
                    "proxy": rec.get("proxy"),
                    "delay": rec.get("delay", 0),
                    "validated_at": rec.get("validated_at", history_now),
                    "hits": int(rec.get("hits") or 0),
                    "misses": misses,
                }
    for key, rec in history_nodes.items():
        if key in new_history or key in target_keys or key not in pool_by_key:
            continue
        if isinstance(rec, dict):
            new_history[key] = rec
    if len(new_history) > HISTORY_MAX:
        new_history = dict(
            sorted(
                new_history.items(),
                key=lambda kv: (int(kv[1].get("delay") or 10**9), -int(kv[1].get("hits") or 0)),
            )[:HISTORY_MAX]
        )
    try:
        HISTORY_FILE.write_text(
            json.dumps(
                {
                    "updated_at": history_now,
                    "cursor": history_cursor,
                    "pool_size": len(pool_by_key),
                    "nodes": new_history,
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        log(f"warning: failed to write validated history: {exc}")
    log(f"validation history: {len(new_history)} previously validated nodes kept (targets {len(sampled)}, valid {len(valid)})")

    if not valid:
        log("FATAL: no valid nodes found; keeping previous output untouched")
        return 3

    valid.sort(key=lambda item: item[1])
    # Final safety dedupe: keep one node per Clash connection identity and per
    # exported V2Ray connection identity, preferring the lowest-latency node.
    selected: list[dict[str, Any]] = []
    seen_clash: set[str] = set()
    seen_uri: set[str] = set()
    skipped_duplicates = 0
    for proxy, _delay in valid:
        clash_id = dedupe_key(proxy)
        if clash_id in seen_clash:
            skipped_duplicates += 1
            continue
        uri = proxy_to_uri(proxy)
        uri_id = ""
        if uri:
            parsed_uri = parse_uri_line(uri)
            uri_id = dedupe_key(parsed_uri) if parsed_uri else "uri:" + uri.split("#", 1)[0]
        if uri_id and uri_id in seen_uri:
            skipped_duplicates += 1
            continue
        seen_clash.add(clash_id)
        if uri_id:
            seen_uri.add(uri_id)
        selected.append(proxy)
        if len(selected) >= MAX_OUTPUT:
            break
    if skipped_duplicates:
        log(f"final dedupe skipped {skipped_duplicates} duplicate configs/URIs")
    country_counts = assign_display_names(selected)
    log(f"renamed {len(selected)} nodes with flags/country codes: {country_counts}")

    names = [str(p["name"]) for p in selected]
    group_select = "🚀 节点选择"
    group_auto = "♻️ 自动选择"
    clash_config: dict[str, Any] = {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "proxies": [clash_proxy(p) for p in selected],
        "proxy-groups": [
            {
                "name": group_select,
                "type": "select",
                "proxies": [group_auto, "DIRECT", *names],
            },
            {
                "name": group_auto,
                "type": "url-test",
                "url": TEST_URLS[0],
                "interval": 300,
                "tolerance": 50,
                "proxies": names,
            },
        ],
        "rules": [
            "DOMAIN-SUFFIX,local,DIRECT",
            "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
            "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
            f"MATCH,{group_select}",
        ],
    }

    DIST.mkdir(parents=True, exist_ok=True)
    (DIST / "clash.yaml").write_text(
        yaml.safe_dump(clash_config, allow_unicode=True, sort_keys=False, width=100000),
        encoding="utf-8",
    )

    all_uris: list[str] = []
    v2ray_uris: list[str] = []
    protocol_uris: dict[str, list[str]] = {name: [] for name in PROTOCOL_FILES}
    for proxy in selected:
        uri = proxy_to_uri(proxy)
        if not uri:
            continue
        ptype = str(proxy.get("type") or "").strip().lower()
        if ptype == "hy2":
            ptype = "hysteria2"
        all_uris.append(uri)
        if ptype in protocol_uris:
            protocol_uris[ptype].append(uri)
        if ptype in V2RAY_TYPES:
            v2ray_uris.append(uri)
    (DIST / "uri.txt").write_text("\n".join(all_uris) + "\n", encoding="utf-8")
    # v2rayNG / v2rayN use the Xray/V2Ray core: classic base64 URI list only.
    (DIST / "v2ray.txt").write_text(
        base64.b64encode(("\n".join(v2ray_uris) + "\n").encode("utf-8")).decode("ascii") + "\n",
        encoding="utf-8",
    )
    protocol_dir = DIST / "protocols"
    protocol_dir.mkdir(parents=True, exist_ok=True)
    for ptype, filename in PROTOCOL_FILES.items():
        (protocol_dir / filename).write_text(
            "\n".join(protocol_uris[ptype]) + "\n", encoding="utf-8"
        )

    singbox_mixed, singbox_nodes, singbox_skipped = build_singbox_config(selected, inbound_type="mixed")
    singbox_subscription, _, _ = build_singbox_config(selected, inbound_type="tun")
    if singbox_mixed is not None:
        (DIST / "sing-box.json").write_text(
            json.dumps(singbox_mixed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (DIST / "sing-box-nodes.json").write_text(
            json.dumps(singbox_nodes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if singbox_subscription is not None:
            (DIST / "sing-box-subscription.json").write_text(
                json.dumps(singbox_subscription, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        log(
            f"sing-box outputs: {len(singbox_nodes)} node outbounds, "
            f"skipped {singbox_skipped} unsupported nodes"
        )
    else:
        log("WARN: no sing-box compatible nodes; keeping previous sing-box outputs untouched")

    now = dt.datetime.now(dt.timezone.utc)
    client_manifest = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "published": len(selected),
        "clients": {
            "clash-meta": {
                "name": "Clash Meta / Mihomo / FlClash / Clash Verge Rev",
                "file": "clash.yaml",
                "url": BASE_URL + "/clash.yaml",
                "format": "Clash YAML",
                "supported_protocols": sorted(CLASH_TYPES),
                "count": len(clash_config["proxies"]),
            },
            "v2ray": {
                "name": "v2rayNG / v2rayN (Xray core)",
                "file": "v2ray.txt",
                "url": BASE_URL + "/v2ray.txt",
                "format": "base64 URI subscription",
                "supported_protocols": sorted(V2RAY_TYPES),
                "count": len(v2ray_uris),
            },
            "sing-box": {
                "name": "sing-box",
                "file": "sing-box-subscription.json",
                "config_file": "sing-box.json",
                "nodes_file": "sing-box-nodes.json",
                "url": BASE_URL + "/sing-box-subscription.json",
                "format": "sing-box JSON (TUN subscription) / mixed config / outbounds",
                "supported_protocols": sorted(SINGBOX_TYPES),
                "count": len(singbox_nodes),
                "skipped": singbox_skipped,
            },
            "all-uri": {
                "name": "全协议 URI（NekoBox 等支持全部协议的客户端）",
                "file": "uri.txt",
                "url": BASE_URL + "/uri.txt",
                "format": "plain URI list",
                "supported_protocols": sorted(CLASH_TYPES),
                "count": len(all_uris),
            },
        },
        "protocol_files": {
            ptype: {
                "file": f"protocols/{PROTOCOL_FILES[ptype]}",
                "url": f"{BASE_URL}/protocols/{PROTOCOL_FILES[ptype]}",
                "protocol": ptype,
                "count": len(protocol_uris[ptype]),
            }
            for ptype in PROTOCOL_FILES
        },
    }
    (DIST / "clients.json").write_text(
        json.dumps(client_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log(
        "client subscriptions: clash=%d, v2ray=%d, sing-box=%d, all-uri=%d; "
        "protocol files: %s"
        % (
            len(clash_config["proxies"]),
            len(v2ray_uris),
            len(singbox_nodes),
            len(all_uris),
            ", ".join(f"{p}:{len(protocol_uris[p])}" for p in PROTOCOL_FILES),
        )
    )

    stats_payload = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_local": (now + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "sources": sources_total,
        "sources_ok": sources_ok,
        "sources_checked": sources_checked_count,
        "sources_removed": sources_removed_count,
        "candidates": len(deduped),
        "duplicates_removed": duplicates_removed,
        "duplicate_groups": duplicate_group_count,
        "pool_file": "all.yaml",
        "sample_size": len(sampled),
        "sample_seed": sample_seed,
        "validated": len(valid),
        "published": len(selected),
        "v2ray_uris": len(v2ray_uris),
        "all_uris": len(all_uris),
        "clients_file": "clients.json",
        "client_counts": {cid: info["count"] for cid, info in client_manifest["clients"].items()},
        "protocol_files": {ptype: {"file": f"protocols/{PROTOCOL_FILES[ptype]}", "count": len(protocol_uris[ptype])} for ptype in PROTOCOL_FILES},
        "singbox_nodes": len(singbox_nodes),
        "singbox_skipped": singbox_skipped,
        "singbox_files": {
            "config": "sing-box.json",
            "subscription": "sing-box-subscription.json",
            "nodes": "sing-box-nodes.json",
        },
        "protocols": {p: sum(1 for n in selected if n.get("type") == p) for p in sorted({str(n.get("type")) for n in selected})},
        "source_status": (
            pool_meta.get("source_status")
            if validate_pool and pool_meta.get("source_status")
            else sorted(stats, key=lambda s: str(s.get("name")))
        ),
        "pool_stats": {
            "updated_at": pool_meta.get("updated_at", ""),
            "updated_local": pool_meta.get("updated_local", ""),
        },
        "raw_archive": pool_meta.get("raw_archive") if validate_pool else archive_summary,
        "note": (
            "Raw source responses are archived hourly as plain text in raw/YYYY-MM/DD/HHMMSS.txt before parsing/dedupe/test "
            "and kept for 3 days. The complete deduplicated pool is saved in dist/all.yaml before "
            "validation. A small random sample is tested in GitHub Actions with mihomo; every "
            "published node passed a real HTTPS request before being renamed."
        ),
    }
    (DIST / "stats.json").write_text(json.dumps(stats_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>节点订阅 · Clash / V2Ray</title>
<style>body{{font-family:system-ui,-apple-system,"PingFang SC",sans-serif;max-width:720px;margin:32px auto;padding:0 18px;line-height:1.65;color:#1d232b}}code,textarea{{font-family:ui-monospace,Menlo,monospace}}textarea{{width:100%;height:110px}}a{{word-break:break-all}}li{{margin:10px 0}}</style></head>
<body><h1>节点订阅 · Clash / V2Ray</h1>
<p>免费公共节点自动采集与可用性验证。每个节点发布前都通过 mihomo 真实发起 HTTPS 请求，失败节点直接丢弃。</p>
<p>最近更新（UTC）：<code>{stats_payload['updated_at']}</code><br>当前发布 <strong>{len(selected)}</strong> 个可用节点，V2Ray 兼容链接 <strong>{len(v2ray_uris)}</strong> 条；共配置 <strong>{stats_payload['sources']}</strong> 个数据源，其中 <strong>{stats_payload['sources_ok']}</strong> 个可用。去重后候选 <strong>{stats_payload['candidates']}</strong> 个，移除重复配置 <strong>{stats_payload['duplicates_removed']}</strong> 个；随机取样 <strong>{stats_payload['sample_size']}</strong> 个验证，通过 <strong>{stats_payload['validated']}</strong> 个。</p>
<h2>订阅链接</h2><ul>
<li>Clash Meta / Mihomo / FlClash（SS、VMess、VLESS、Trojan、Hysteria2、TUIC、AnyTLS）：<a href="./clash.yaml">clash.yaml</a>（{len(clash_config["proxies"])} 个）</li>
<li>v2rayNG / v2rayN（Xray core，只含 SS、VMess、VLESS、Trojan）：<a href="./v2ray.txt">v2ray.txt</a>（{len(v2ray_uris)} 个）</li>
<li>sing-box 完整配置（mixed 入站）：<a href="./sing-box.json">sing-box.json</a></li>
<li>sing-box 订阅配置（TUN 入站）：<a href="./sing-box-subscription.json">sing-box-subscription.json</a>（{len(singbox_nodes)} 个）</li>
<li>sing-box 仅节点 JSON：<a href="./sing-box-nodes.json">sing-box-nodes.json</a>（{len(singbox_nodes)} 个）</li>
<li>全协议 URI（NekoBox 等支持全部协议的客户端）：<a href="./uri.txt">uri.txt</a>（{len(all_uris)} 个）</li>
<li>客户端协议能力与文件清单：<a href="./clients.json">clients.json</a></li>
<li>抓取统计：<a href="./stats.json">stats.json</a></li>
<li>完整去重节点池（未验证）：<a href="./all.yaml">all.yaml</a>（<a href="./pool-stats.json">pool-stats.json</a>）</li>
<li>原始数据归档（保留 3 天，未去重未测试）：<a href="https://github.com/nilvox/node-subscription/tree/main/raw">raw/</a></li>
<li>去重后未测试的客户端订阅：<a href="./unchecked/clients.json">unchecked/clients.json</a>（Clash / V2Ray / sing-box / URI）</li>
<li>数据源清单：<a href="https://github.com/nilvox/node-subscription/blob/main/sources.json">sources.json</a></li></ul>
<h2>分协议 URI（只含该协议）</h2><ul>{''.join(f'<li>{p} 专用：<a href="./protocols/{PROTOCOL_FILES[p]}">{PROTOCOL_FILES[p]}</a>（{len(protocol_uris[p])} 个）</li>' for p in PROTOCOL_FILES)}</ul>
<h2>Clash 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/clash.yaml</textarea>
<h2>V2Ray 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/v2ray.txt</textarea>
<h2>sing-box 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/sing-box-subscription.json</textarea>
<p>sing-box 完整配置（mixed 入站，本地 127.0.0.1:2080）：<code>https://nilvox.github.io/node-subscription/sing-box.json</code>；仅节点 outbounds JSON：<code>https://nilvox.github.io/node-subscription/sing-box-nodes.json</code>。当前可用节点 <strong>{len(singbox_nodes)}</strong> 个（跳过 {singbox_skipped} 个不支持的类型/传输）。</p>
<p>若 GitHub Pages 访问较慢，可使用 raw 链接：<code>https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/clash.yaml</code> 与 <code>.../dist/v2ray.txt</code>。</p>
<p>GitHub Actions 每小时抓取全部数据源；每次运行的原始响应归档到 raw/YYYY-MM/DD/HHMMSS.txt（纯文本，内含该小时全部原始源文件），保留最近 3 天；随后保存去重节点池、抽样验证、批量改名并更新订阅。</p>
</body></html>
"""
    (DIST / "index.html").write_text(html, encoding="utf-8")

    log(f"DONE: published {len(selected)}/{len(valid)} valid nodes ({proxy_summary(selected)}), {len(v2ray_uris)} v2ray-compatible URIs, {len(all_uris)} total URIs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
