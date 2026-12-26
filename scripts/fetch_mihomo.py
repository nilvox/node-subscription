#!/usr/bin/env python3
"""Download the latest mihomo (Clash.Meta) linux-amd64-compatible binary."""

from __future__ import annotations

import gzip
import json
import os
import platform
import sys
import urllib.request
from pathlib import Path


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/mihomo")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "node-subscription/1.0",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request("https://api.github.com/repos/MetaCubeX/mihomo/releases/latest", headers=headers)
    with opener.open(req, timeout=30) as resp:
        release = json.loads(resp.read(4 * 1024 * 1024))
    assets = release.get("assets") or []
    machine = platform.machine().lower()
    if machine in {"aarch64", "arm64"}:
        target = "linux-arm64"
    elif machine.startswith("armv7"):
        target = "linux-armv7"
    else:
        target = "linux-amd64-compatible"
    candidates = [
        a for a in assets
        if target in str(a.get("name") or "")
        and str(a.get("name") or "").endswith(".gz")
        and "go1" not in str(a.get("name") or "")
    ]
    if not candidates:
        candidates = [
            a for a in assets
            if target in str(a.get("name") or "")
            and str(a.get("name") or "").endswith(".gz")
        ]
    if not candidates:
        raise SystemExit(f"no mihomo asset found for {target}")
    asset = sorted(candidates, key=lambda a: int(a.get("size") or 0))[0]
    url = asset["browser_download_url"]
    print(f"downloading {asset['name']} ({asset.get('size')} bytes)...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "node-subscription/1.0"})
    with opener.open(req, timeout=180) as resp:
        raw = resp.read()
    binary = gzip.decompress(raw)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(binary)
    out.chmod(0o755)
    print(f"mihomo saved: {out} ({len(binary)} bytes, release {release.get('tag_name')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
