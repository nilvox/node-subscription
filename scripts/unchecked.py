#!/usr/bin/env python3
"""Client-specific outputs built from the deduplicated pool before any validation."""

from __future__ import annotations

import base64
import datetime as dt
import json
from pathlib import Path
from typing import Any

import yaml

from nodes import clash_proxy, proxy_to_uri
from singbox import build_singbox_config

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


def _clash_config(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    names = [str(p["name"]) for p in nodes]
    group_select = "🚀 节点选择"
    group_auto = "♻️ 自动选择"
    return {
        "mixed-port": 7890,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "proxies": [clash_proxy(p) for p in nodes],
        "proxy-groups": [
            {"name": group_select, "type": "select", "proxies": [group_auto, "DIRECT", *names]},
            {
                "name": group_auto,
                "type": "url-test",
                "url": "https://www.gstatic.com/generate_204",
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


def build_unchecked_outputs(nodes: list[dict[str, Any]], dist: Path) -> dict[str, Any]:
    """Write unvalidated, deduplicated files for each client format.

    These files intentionally contain every node from the deduplicated pool,
    before the sample validation step and before country/flag renaming.
    """
    out = dist / "unchecked"
    out.mkdir(parents=True, exist_ok=True)

    (out / "clash.yaml").write_text(
        yaml.safe_dump(_clash_config(nodes), allow_unicode=True, sort_keys=False, width=100000),
        encoding="utf-8",
    )

    all_uris: list[str] = []
    v2ray_uris: list[str] = []
    protocol_uris: dict[str, list[str]] = {name: [] for name in PROTOCOL_FILES}
    uri_failed = 0
    for proxy in nodes:
        uri = proxy_to_uri(proxy)
        if not uri:
            uri_failed += 1
            continue
        ptype = str(proxy.get("type") or "").strip().lower()
        if ptype == "hy2":
            ptype = "hysteria2"
        all_uris.append(uri)
        if ptype in protocol_uris:
            protocol_uris[ptype].append(uri)
        if ptype in V2RAY_TYPES:
            v2ray_uris.append(uri)

    (out / "uri.txt").write_text("\n".join(all_uris) + "\n", encoding="utf-8")
    (out / "v2ray.txt").write_text(
        base64.b64encode(("\n".join(v2ray_uris) + "\n").encode("utf-8")).decode("ascii") + "\n",
        encoding="utf-8",
    )
    proto_dir = out / "protocols"
    proto_dir.mkdir(parents=True, exist_ok=True)
    for ptype, filename in PROTOCOL_FILES.items():
        (proto_dir / filename).write_text("\n".join(protocol_uris[ptype]) + "\n", encoding="utf-8")

    sb_mixed, sb_nodes, sb_skipped = build_singbox_config(nodes, inbound_type="mixed")
    sb_sub, _, _ = build_singbox_config(nodes, inbound_type="tun")
    if sb_mixed is not None:
        (out / "sing-box.json").write_text(
            json.dumps(sb_mixed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (out / "sing-box-nodes.json").write_text(
            json.dumps(sb_nodes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if sb_sub is not None:
            (out / "sing-box-subscription.json").write_text(
                json.dumps(sb_sub, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

    now = dt.datetime.now(dt.timezone.utc)
    manifest = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tested": False,
        "note": "去重后的完整候选池，未做抽样验证、未剔除不可用节点、未做国旗改名；客户端请自行测速。",
        "pool_count": len(nodes),
        "uri_failed": uri_failed,
        "clients": {
            "clash-meta": {
                "name": "Clash Meta / Mihomo / FlClash / Clash Verge Rev",
                "file": "unchecked/clash.yaml",
                "url": BASE_URL + "/unchecked/clash.yaml",
                "format": "Clash YAML（未验证）",
                "supported_protocols": sorted(CLASH_TYPES),
                "count": len(nodes),
            },
            "v2ray": {
                "name": "v2rayNG / v2rayN (Xray core)",
                "file": "unchecked/v2ray.txt",
                "url": BASE_URL + "/unchecked/v2ray.txt",
                "format": "base64 URI subscription（未验证）",
                "supported_protocols": sorted(V2RAY_TYPES),
                "count": len(v2ray_uris),
            },
            "sing-box": {
                "name": "sing-box",
                "file": "unchecked/sing-box-subscription.json",
                "config_file": "unchecked/sing-box.json",
                "nodes_file": "unchecked/sing-box-nodes.json",
                "url": BASE_URL + "/unchecked/sing-box-subscription.json",
                "format": "sing-box JSON（未验证）",
                "supported_protocols": sorted(SINGBOX_TYPES),
                "count": len(sb_nodes),
                "skipped": sb_skipped,
            },
            "all-uri": {
                "name": "全协议 URI（NekoBox 等）",
                "file": "unchecked/uri.txt",
                "url": BASE_URL + "/unchecked/uri.txt",
                "format": "plain URI list（未验证）",
                "supported_protocols": sorted(CLASH_TYPES),
                "count": len(all_uris),
            },
        },
        "protocol_files": {
            ptype: {
                "file": f"unchecked/protocols/{filename}",
                "url": f"{BASE_URL}/unchecked/protocols/{filename}",
                "protocol": ptype,
                "count": len(protocol_uris[ptype]),
            }
            for ptype, filename in PROTOCOL_FILES.items()
        },
    }
    (out / "clients.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest
