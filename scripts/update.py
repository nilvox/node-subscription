#!/usr/bin/env python3
"""Fetch public free-node sources, validate every proxy with mihomo and publish subscriptions."""

from __future__ import annotations

import base64
import concurrent.futures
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
SAMPLE_SIZE = int(os.environ.get("SAMPLE_SIZE", "500"))
MAX_OUTPUT = 500
FETCH_CONCURRENCY = 20
BATCH_SIZE = 150
TEST_CONCURRENCY = 80
TEST_TIMEOUT_MS = 5000
TEST_URLS = [
    "https://www.gstatic.com/generate_204",
    "https://cp.cloudflare.com/generate_204",
]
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
    migrate_legacy_day,
    new_staging_dir,
    pack_snapshot,
    prune_archive,
    save_raw,
)
from singbox import build_singbox_config  # noqa: E402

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


def resolve_source_url(source: dict[str, Any]) -> str:
    """Resolve latest daily file for github_latest sources."""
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
    latest = sorted(names)[-1]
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
        if archive_dir is not None:
            try:
                raw_path, raw_bytes = save_raw(archive_dir, name, text, url)
                stat["raw_file"] = raw_path.name
                stat["raw_bytes"] = raw_bytes
            except Exception as archive_exc:  # noqa: BLE001
                stat["archive_error"] = str(archive_exc)[:160]
        nodes = extract_nodes(text, name)
        stat["parsed"] = len(nodes)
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
        log(f"loaded stored deduped pool: {len(nodes)} nodes from {pool_path}")
    else:
        log(f"loading {len(sources)} sources...")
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
                    stats.append({k: v for k, v in stat.items() if k != "nodes"})
                    nodes.extend(stat.get("nodes") or [])

            if archive_dir is not None:
                archive_dir.mkdir(parents=True, exist_ok=True)
                migrated = migrate_legacy_day(archive_dir)
                removed_days = prune_archive()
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
                snapshot_path = pack_snapshot(staging_dir, archive_dir, archive_index, when=run_at)
                snapshots_today = len(list(archive_dir.glob("*.tar.gz")))
                archive_summary = {
                    "day_dir": str(archive_dir.relative_to(ROOT)),
                    "retention_days": RETENTION_DAYS,
                    "snapshots_today": snapshots_today,
                    "last_snapshot": str(snapshot_path.relative_to(ROOT)),
                    "files": sum(1 for s in stats if s.get("raw_file")),
                    "bytes": sum(int(s.get("raw_bytes") or 0) for s in stats),
                }
                log(
                    f"hourly raw snapshot saved: {archive_summary['files']} files, "
                    f"{archive_summary['bytes']} bytes -> {snapshot_path.relative_to(ROOT)}"
                    f" (today snapshots: {snapshots_today})"
                    + (f"; migrated {len(migrated)} legacy snapshot(s)" if migrated else "")
                    + (f"; pruned {len(removed_days)} old day dirs" if removed_days else "")
                )
        finally:
            if staging_dir is not None and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        if dry:
            log(f"parsed total {len(nodes)}; sample: {proxy_summary(nodes)}")
            return 0
        sources_total = len(sources)
        sources_ok = sum(1 for s in stats if not s.get("error"))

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
        for node in deduped:
            item = dict(node)
            item["name"] = make_unique_name(item.get("name"), pool_used)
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
            "sources_ok": sum(1 for s in stats if not s.get("error")),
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
        if pool_only:
            log("DONE: pool-only mode; validation and published subscriptions left untouched")
            return 0

    # Validate a random sample of the unique pool; never validate the whole pool.
    sample_seed = ""
    if len(deduped) > SAMPLE_SIZE:
        sample_seed = os.environ.get("SAMPLE_SEED") or (
            dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S") + f":{SAMPLE_SIZE}"
        )
        sampled = random.Random(sample_seed).sample(deduped, SAMPLE_SIZE)
        log(f"sampled {len(sampled)} of {len(deduped)} unique candidates for validation (seed {sample_seed})")
    else:
        sampled = list(deduped)
        log(f"validating all {len(sampled)} unique candidates (pool smaller than sample size {SAMPLE_SIZE})")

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

    uris: list[str] = []
    for proxy in selected:
        uri = proxy_to_uri(proxy)
        if uri:
            uris.append(uri)
    (DIST / "uri.txt").write_text("\n".join(uris) + "\n", encoding="utf-8")
    (DIST / "v2ray.txt").write_text(
        base64.b64encode(("\n".join(uris) + "\n").encode("utf-8")).decode("ascii") + "\n",
        encoding="utf-8",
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
    stats_payload = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "updated_local": (now + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "sources": sources_total,
        "sources_ok": sources_ok,
        "candidates": len(deduped),
        "duplicates_removed": duplicates_removed,
        "duplicate_groups": duplicate_group_count,
        "pool_file": "all.yaml",
        "sample_size": len(sampled),
        "sample_seed": sample_seed,
        "validated": len(valid),
        "published": len(selected),
        "v2ray_uris": len(uris),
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
            "Raw source responses are archived hourly in raw/YYYY-MM/DD/HHMMSS.tar.gz before parsing/dedupe/test "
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
<p>最近更新（UTC）：<code>{stats_payload['updated_at']}</code><br>当前发布 <strong>{len(selected)}</strong> 个可用节点，V2Ray 链接 <strong>{len(uris)}</strong> 条；共配置 <strong>{stats_payload['sources']}</strong> 个数据源，其中 <strong>{stats_payload['sources_ok']}</strong> 个可用。去重后候选 <strong>{stats_payload['candidates']}</strong> 个，移除重复配置 <strong>{stats_payload['duplicates_removed']}</strong> 个；随机取样 <strong>{stats_payload['sample_size']}</strong> 个验证，通过 <strong>{stats_payload['validated']}</strong> 个。</p>
<h2>订阅链接</h2><ul>
<li>Clash / Mihomo：<a href="./clash.yaml">clash.yaml</a></li>
<li>V2Ray / v2rayN / v2rayNG：<a href="./v2ray.txt">v2ray.txt</a></li>
<li>sing-box 完整配置：<a href="./sing-box.json">sing-box.json</a></li>
<li>sing-box 订阅配置（TUN 入站）：<a href="./sing-box-subscription.json">sing-box-subscription.json</a></li>
<li>sing-box 仅节点 JSON：<a href="./sing-box-nodes.json">sing-box-nodes.json</a></li>
<li>纯 URI 列表：<a href="./uri.txt">uri.txt</a></li>
<li>抓取统计：<a href="./stats.json">stats.json</a></li>
<li>完整去重节点池（未验证）：<a href="./all.yaml">all.yaml</a>（<a href="./pool-stats.json">pool-stats.json</a>）</li>
<li>原始数据归档（保留 3 天，未去重未测试）：<a href="https://github.com/nilvox/node-subscription/tree/main/raw">raw/</a></li>
<li>数据源清单：<a href="https://github.com/nilvox/node-subscription/blob/main/sources.json">sources.json</a></li></ul>
<h2>Clash 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/clash.yaml</textarea>
<h2>V2Ray 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/v2ray.txt</textarea>
<h2>sing-box 订阅地址</h2><textarea readonly>https://nilvox.github.io/node-subscription/sing-box-subscription.json</textarea>
<p>sing-box 完整配置（mixed 入站，本地 127.0.0.1:2080）：<code>https://nilvox.github.io/node-subscription/sing-box.json</code>；仅节点 outbounds JSON：<code>https://nilvox.github.io/node-subscription/sing-box-nodes.json</code>。当前可用节点 <strong>{len(singbox_nodes)}</strong> 个（跳过 {singbox_skipped} 个不支持的类型/传输）。</p>
<p>若 GitHub Pages 访问较慢，可使用 raw 链接：<code>https://raw.githubusercontent.com/nilvox/node-subscription/main/dist/clash.yaml</code> 与 <code>.../dist/v2ray.txt</code>。</p>
<p>GitHub Actions 每小时抓取全部数据源；每次运行的原始响应归档到 raw/YYYY-MM/DD/HHMMSS.tar.gz（内含全部原始源文件），保留最近 3 天；随后保存去重节点池、抽样验证、批量改名并更新订阅。</p>
</body></html>
"""
    (DIST / "index.html").write_text(html, encoding="utf-8")

    log(f"DONE: published {len(selected)}/{len(valid)} valid nodes ({proxy_summary(selected)}), {len(uris)} v2ray URIs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
