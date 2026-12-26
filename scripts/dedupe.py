#!/usr/bin/env python3
"""Remove duplicate proxy configurations from Clash YAML or V2Ray subscriptions."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

try:
    from nodes import dedupe_key, extract_nodes, proxy_to_uri
except ImportError:  # pragma: no cover - when imported as a module
    from .nodes import dedupe_key, extract_nodes, proxy_to_uri


def _dedupe_with_map(
    items: list[Any], *, max_names: int = 50
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Keep the first occurrence of each configuration and build a rename map."""
    kept: list[dict[str, Any]] = []
    groups: dict[str, dict[str, Any]] = {}
    index: dict[str, int] = {}
    rename: dict[str, str] = {}

    for item in items:
        if not isinstance(item, dict):
            continue
        key = dedupe_key(item)
        if key in index:
            group = groups[key]
            group["count"] += 1
            name = str(item.get("name") or "")
            if name and len(group["duplicate_names"]) < max_names:
                group["duplicate_names"].append(name)
            kept_name = group["kept"]
            if name and kept_name and name != kept_name:
                rename.setdefault(name, kept_name)
            continue
        kept_name = str(item.get("name") or "")
        index[key] = len(kept)
        kept.append(item)
        groups[key] = {
            "kept": kept_name,
            "count": 1,
            "duplicate_names": [],
        }

    report_groups: list[dict[str, Any]] = []
    for key, group in groups.items():
        if group["count"] <= 1:
            continue
        report_groups.append(
            {
                "fingerprint": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                "kept": group["kept"],
                "count": group["count"],
                "duplicate_names": group["duplicate_names"],
            }
        )
    return kept, report_groups, rename


def dedupe_nodes(nodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return unique proxies (first occurrence wins) and duplicate group summaries."""
    kept, groups, _rename = _dedupe_with_map(nodes)
    return kept, groups


def _remap_clash_config(data: dict[str, Any], kept: list[dict[str, Any]], rename: dict[str, str]) -> None:
    data["proxies"] = kept

    # Update dialer-proxy references inside the surviving proxy entries.
    for proxy in kept:
        dialer = proxy.get("dialer-proxy")
        if isinstance(dialer, str) and dialer in rename:
            proxy["dialer-proxy"] = rename[dialer]

    groups = data.get("proxy-groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("proxies"), list):
                continue
            seen: set[str] = set()
            rewritten: list[Any] = []
            for name in group["proxies"]:
                if isinstance(name, str):
                    name = rename.get(name, name)
                    if name in seen:
                        continue
                    seen.add(name)
                rewritten.append(name)
            group["proxies"] = rewritten

    rules = data.get("rules")
    if isinstance(rules, list) and rename:
        rewritten_rules: list[Any] = []
        for rule in rules:
            if not isinstance(rule, str):
                rewritten_rules.append(rule)
                continue
            parts = rule.split(",")
            parts = [rename.get(part, part) for part in parts]
            rewritten_rules.append(",".join(parts))
        data["rules"] = rewritten_rules


def dedupe_text(text: str, fmt: str = "auto", output_suffix: str = "") -> tuple[str, str, int, int, list[dict[str, Any]]]:
    """Dedupe subscription/config text.

    Returns (output_text, output_format, input_count, removed_count, duplicate_groups).
    """
    import yaml

    config: dict[str, Any] | None = None
    try:
        loaded = yaml.safe_load(text)
        if isinstance(loaded, dict) and isinstance(loaded.get("proxies"), list):
            config = loaded
    except Exception:
        config = None

    if config is not None:
        original = [p for p in config.get("proxies", []) if isinstance(p, dict)]
        kept, groups, rename = _dedupe_with_map(original)
        _remap_clash_config(config, kept, rename)
        out = yaml.safe_dump(config, allow_unicode=True, sort_keys=False, width=100000)
        return out, "clash", len(original), len(original) - len(kept), groups

    nodes = extract_nodes(text)
    kept, groups = dedupe_nodes(nodes)
    removed = len(nodes) - len(kept)

    if fmt == "v2ray" or (fmt == "auto" and output_suffix.lower().endswith(".txt")):
        uris: list[str] = []
        for node in kept:
            uri = proxy_to_uri(node)
            if uri:
                uris.append(uri)
        payload = ("\n".join(uris) + "\n") if uris else ""
        out = base64.b64encode(payload.encode("utf-8")).decode("ascii") + "\n"
        return out, "v2ray", len(nodes), removed, groups

    out = yaml.safe_dump({"proxies": kept}, allow_unicode=True, sort_keys=False, width=100000)
    return out, "clash", len(nodes), removed, groups


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="删除 Clash/V2Ray 节点配置中的重复节点")
    parser.add_argument("input", help="输入文件（Clash YAML 或 V2Ray/URI 订阅）")
    parser.add_argument("-o", "--output", help="输出文件；省略时写到标准输出")
    parser.add_argument("-i", "--in-place", action="store_true", help="直接覆盖输入文件")
    parser.add_argument("-f", "--format", choices=["auto", "clash", "v2ray"], default="auto", help="输出格式")
    parser.add_argument("--report", help="把重复分组统计写入 JSON 文件")
    args = parser.parse_args(argv)

    if args.in_place and args.output:
        parser.error("--in-place 与 --output 只能选一个")
    src = Path(args.input)
    text = src.read_text(encoding="utf-8", errors="replace")

    out_path: Path | None
    if args.in_place:
        out_path = src
    elif args.output:
        out_path = Path(args.output)
    else:
        out_path = None

    out_text, out_fmt, input_count, removed, groups = dedupe_text(
        text, args.format, out_path.suffix if out_path else ""
    )
    if input_count == 0:
        print(f"错误：{src} 中没有解析到节点", file=sys.stderr)
        return 2

    if out_path is None:
        sys.stdout.write(out_text)
    else:
        out_path.write_text(out_text, encoding="utf-8")

    report = {
        "input": str(src),
        "output": str(out_path) if out_path else "-",
        "format": out_fmt,
        "input_nodes": input_count,
        "unique_nodes": input_count - removed,
        "duplicates_removed": removed,
        "duplicate_groups": groups,
    }
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"去重完成：输入 {input_count} 个节点，保留 {input_count - removed} 个"
        f"（移除 {removed} 个重复配置，{len(groups)} 组重复）",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
