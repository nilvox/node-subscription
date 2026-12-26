#!/usr/bin/env python3
"""Convert published Clash/Mihomo proxies into sing-box outbounds/config."""

from __future__ import annotations

from typing import Any

_UTLS_FINGERPRINTS = {
    "chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random",
}
_VMESS_SECURITY = {
    "auto", "none", "zero", "aes-128-gcm", "chacha20-poly1305", "aes-128-ctr",
}


def _port(value: Any) -> int | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return None
    return port if 0 < port <= 65535 else None


def _mbps(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return int(number) if number > 0 else None
    first = str(value).strip().split(" ", 1)[0]
    try:
        number = float(first)
    except ValueError:
        return None
    return int(number) if number > 0 else None


def _tls_object(proxy: dict[str, Any], *, required: bool = False) -> dict[str, Any] | None:
    reality = proxy.get("reality-opts")
    if not (
        required
        or proxy.get("tls")
        or proxy.get("servername")
        or proxy.get("sni")
        or (isinstance(reality, dict) and reality)
    ):
        return None
    tls: dict[str, Any] = {"enabled": True}
    sni = proxy.get("servername") or proxy.get("sni")
    if sni:
        tls["server_name"] = str(sni)
    if proxy.get("skip-cert-verify"):
        tls["insecure"] = True
    alpn = proxy.get("alpn")
    if isinstance(alpn, list) and alpn:
        alpn_list = [str(a).strip() for a in alpn if str(a).strip()]
        if alpn_list:
            tls["alpn"] = alpn_list
    fingerprint = str(proxy.get("client-fingerprint") or "").strip().lower()
    if isinstance(reality, dict) and reality.get("public-key"):
        tls["reality"] = {
            "enabled": True,
            "public_key": str(reality["public-key"]),
        }
        short_id = reality.get("short-id")
        if short_id:
            tls["reality"]["short_id"] = str(short_id)
        fingerprint = fingerprint or "chrome"
    if fingerprint:
        if fingerprint not in _UTLS_FINGERPRINTS:
            fingerprint = "chrome"
        tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
    return tls


def _transport(proxy: dict[str, Any]) -> dict[str, Any] | None:
    net = str(proxy.get("network") or "").strip().lower()
    if not net:
        if proxy.get("ws-opts"):
            net = "ws"
        elif proxy.get("grpc-opts"):
            net = "grpc"
        elif proxy.get("h2-opts"):
            net = "h2"
        else:
            net = "tcp"
    if net in {"tcp", "raw", "none"}:
        if proxy.get("http-opts"):
            return None  # HTTP/1.1 header obfuscation has no sing-box V2Ray transport equivalent.
        return {}
    if net in {"ws", "websocket"}:
        opts = proxy.get("ws-opts") if isinstance(proxy.get("ws-opts"), dict) else {}
        path = str(opts.get("path") or "/")
        headers = opts.get("headers") if isinstance(opts.get("headers"), dict) else {}
        host = ""
        for key, value in headers.items():
            if str(key).lower() == "host":
                host = str(value)
                break
        if proxy.get("v2ray-http-upgrade"):
            transport: dict[str, Any] = {"type": "httpupgrade", "path": path}
            if host:
                transport["host"] = host
        else:
            transport = {"type": "ws", "path": path}
            if host:
                transport["headers"] = {"Host": host}
        return transport
    if net in {"grpc", "gun"}:
        opts = proxy.get("grpc-opts") if isinstance(proxy.get("grpc-opts"), dict) else {}
        service = str(opts.get("grpc-service-name") or "")
        transport = {"type": "grpc"}
        if service:
            transport["service_name"] = service
        return transport
    if net == "h2":
        opts = proxy.get("h2-opts") if isinstance(proxy.get("h2-opts"), dict) else {}
        transport = {"type": "http"}
        hosts = opts.get("host") or []
        if isinstance(hosts, str):
            hosts = [hosts]
        hosts = [str(h).strip() for h in hosts if str(h).strip()]
        if hosts:
            transport["host"] = hosts
        path = opts.get("path")
        if path:
            transport["path"] = str(path)
        return transport
    return None


def _ss_plugin(proxy: dict[str, Any]) -> tuple[str, str] | None:
    plugin = str(proxy.get("plugin") or "").strip().lower()
    if not plugin:
        return "", ""
    opts = proxy.get("plugin-opts") if isinstance(proxy.get("plugin-opts"), dict) else {}
    if plugin in {"obfs", "simple-obfs", "obfs-local"}:
        parts = [f"obfs={opts.get('mode') or 'http'}"]
        if opts.get("host"):
            parts.append(f"obfs-host={opts['host']}")
        return "obfs-local", ";".join(parts)
    if plugin == "v2ray-plugin":
        parts = [f"mode={opts.get('mode') or 'websocket'}"]
        if opts.get("tls"):
            parts.append("tls")
        if opts.get("host"):
            parts.append(f"host={opts['host']}")
        if opts.get("path"):
            parts.append(f"path={opts['path']}")
        if opts.get("mux") is False:
            parts.append("mux=0")
        return "v2ray-plugin", ";".join(parts)
    return None


def proxy_to_singbox(proxy: dict[str, Any], tag: str | None = None) -> dict[str, Any] | None:
    """Return one sing-box outbound, or None when the Clash node is unsupported."""
    kind = str(proxy.get("type") or "").lower()
    server = str(proxy.get("server") or "").strip()
    port = _port(proxy.get("port"))
    name = str(tag or proxy.get("name") or "").strip()
    if not kind or not server or port is None or not name:
        return None
    common: dict[str, Any] = {"tag": name, "server": server, "server_port": port}

    if kind in {"ss", "shadowsocks"}:
        method = str(proxy.get("cipher") or "").strip()
        password = proxy.get("password")
        if not method or password is None:
            return None
        plugin = _ss_plugin(proxy)
        if plugin is None:
            return None
        outbound: dict[str, Any] = {
            "type": "shadowsocks", **common, "method": method, "password": str(password),
        }
        if plugin[0]:
            outbound["plugin"] = plugin[0]
            if plugin[1]:
                outbound["plugin_opts"] = plugin[1]
        return outbound

    if kind == "vmess":
        uuid = str(proxy.get("uuid") or "").strip()
        if not uuid:
            return None
        security = str(proxy.get("cipher") or "auto").strip().lower()
        if security not in _VMESS_SECURITY:
            security = "auto"
        try:
            alter_id = int(proxy.get("alterId") or 0)
        except (TypeError, ValueError):
            alter_id = 0
        outbound = {
            "type": "vmess", **common, "uuid": uuid, "security": security,
            "alter_id": alter_id,
        }
        transport = _transport(proxy)
        if transport is None:
            return None
        if transport:
            outbound["transport"] = transport
        tls = _tls_object(proxy)
        if tls:
            outbound["tls"] = tls
        return outbound

    if kind == "vless":
        uuid = str(proxy.get("uuid") or "").strip()
        if not uuid:
            return None
        outbound = {"type": "vless", **common, "uuid": uuid}
        flow = str(proxy.get("flow") or "").strip()
        if flow:
            outbound["flow"] = flow
        transport = _transport(proxy)
        if transport is None:
            return None
        if transport:
            outbound["transport"] = transport
        tls = _tls_object(proxy)
        if tls:
            outbound["tls"] = tls
        return outbound

    if kind == "trojan":
        password = proxy.get("password")
        if password is None or not str(password):
            return None
        outbound = {"type": "trojan", **common, "password": str(password)}
        transport = _transport(proxy)
        if transport is None:
            return None
        if transport:
            outbound["transport"] = transport
        tls = _tls_object(proxy, required=True)
        if tls:
            outbound["tls"] = tls
        return outbound

    if kind == "hysteria2":
        password = proxy.get("password")
        if password is None or not str(password):
            return None
        outbound = {"type": "hysteria2", **common, "password": str(password)}
        up = _mbps(proxy.get("up"))
        down = _mbps(proxy.get("down"))
        if up:
            outbound["up_mbps"] = up
        if down:
            outbound["down_mbps"] = down
        obfs = str(proxy.get("obfs") or "").strip().lower()
        if obfs:
            obfs_password = proxy.get("obfs-password")
            if obfs != "salamander" or not obfs_password:
                return None
            outbound["obfs"] = {"type": "salamander", "password": str(obfs_password)}
        tls = _tls_object(proxy, required=True)
        if tls:
            outbound["tls"] = tls
        return outbound

    if kind == "tuic":
        uuid = str(proxy.get("uuid") or "").strip()
        password = proxy.get("password")
        if not uuid or password is None:
            return None
        outbound = {"type": "tuic", **common, "uuid": uuid, "password": str(password)}
        congestion = str(proxy.get("congestion-controller") or "bbr").strip().lower()
        if congestion in {"cubic", "new_reno", "bbr"}:
            outbound["congestion_control"] = congestion
        relay_mode = str(proxy.get("udp-relay-mode") or "native").strip().lower()
        if relay_mode in {"native", "quic"}:
            outbound["udp_relay_mode"] = relay_mode
        tls = _tls_object(proxy, required=True)
        if tls:
            outbound["tls"] = tls
        return outbound

    if kind == "anytls":
        password = proxy.get("password")
        if password is None or not str(password):
            return None
        outbound = {"type": "anytls", **common, "password": str(password)}
        tls = _tls_object(proxy, required=True)
        if tls:
            outbound["tls"] = tls
        return outbound

    return None


def build_singbox_outbounds(
    proxies: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Convert proxies to uniquely tagged sing-box node outbounds."""
    nodes: list[dict[str, Any]] = []
    skipped = 0
    used_tags: set[str] = set()
    for proxy in proxies:
        base = str(proxy.get("name") or "node").strip() or "node"
        tag = base
        index = 2
        while tag in used_tags:
            tag = f"{base} #{index}"
            index += 1
        outbound = proxy_to_singbox(proxy, tag=tag)
        if outbound is None:
            skipped += 1
            continue
        used_tags.add(tag)
        nodes.append(outbound)
    return nodes, skipped


def build_singbox_config(
    proxies: list[dict[str, Any]], *, inbound_type: str = "mixed",
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], int]:
    """Return a complete sing-box config, node outbounds, and skipped count."""
    nodes, skipped = build_singbox_outbounds(proxies)
    if not nodes:
        return None, [], skipped
    tags = [str(n["tag"]) for n in nodes]
    if inbound_type == "tun":
        inbounds: list[dict[str, Any]] = [
            {
                "type": "tun",
                "tag": "tun-in",
                "interface_name": "singbox_tun",
                "address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
                "auto_route": True,
                "strict_route": True,
                "stack": "system",
            }
        ]
    else:
        inbounds = [
            {
                "type": "mixed",
                "tag": "mixed-in",
                "listen": "127.0.0.1",
                "listen_port": 2080,
            }
        ]
    config: dict[str, Any] = {
        "log": {"level": "info", "timestamp": True},
        "inbounds": inbounds,
        "outbounds": [
            {
                "type": "selector",
                "tag": "Proxy",
                "outbounds": ["Auto", *tags],
                "default": "Auto",
            },
            {
                "type": "urltest",
                "tag": "Auto",
                "outbounds": tags,
                "url": "https://www.gstatic.com/generate_204",
                "interval": "3m",
                "tolerance": 50,
            },
            {"type": "direct", "tag": "DIRECT"},
            *nodes,
        ],
        "route": {
            "auto_detect_interface": True,
            "final": "Proxy",
            "rules": [
                {"action": "sniff"},
                {"ip_is_private": True, "outbound": "DIRECT"},
            ],
        },
    }
    return config, nodes, skipped
