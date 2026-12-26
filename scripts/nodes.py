#!/usr/bin/env python3
"""Parse Clash YAML / V2Ray subscriptions and convert between share URIs and Clash proxies."""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from typing import Any

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None

SUPPORTED_TYPES = {
    "ss",
    "vmess",
    "vless",
    "trojan",
    "hysteria2",
    "tuic",
    "anytls",
}

URI_SCHEMES = {
    "ss",
    "vmess",
    "vless",
    "trojan",
    "hysteria2",
    "hy2",
    "tuic",
    "anytls",
}

_PRIVATE_KEY = re.compile(r"^_")


def b64decode_text(value: str) -> str | None:
    """Decode standard or URL-safe base64, tolerating missing padding."""
    raw = re.sub(r"\s+", "", value or "")
    if not raw:
        return None
    for alt in (raw, raw.replace("-", "+").replace("_", "/")):
        padded = alt + "=" * (-len(alt) % 4)
        try:
            return base64.b64decode(padded, validate=False).decode("utf-8")
        except Exception:
            continue
    return None


def clean_name(value: Any, fallback: str = "node") -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return (text or fallback)[:72]


def _strip_brackets(host: str) -> str:
    host = str(host or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def _valid_host_port(host: Any, port: Any) -> tuple[str, int] | None:
    host = _strip_brackets(str(host or "").strip())
    if not host or any(ch in host for ch in " \t\r\n/#?@[]"):
        return None
    try:
        port = int(port)
    except Exception:
        return None
    if not (1 <= port <= 65535):
        return None
    return host, port


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key) or []
    return (vals[0] or default).strip() if vals else default


def _bool_query(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _split_query(part: str) -> tuple[str, dict[str, list[str]]]:
    if "?" not in part:
        return part, {}
    base, raw_q = part.split("?", 1)
    return base, urllib.parse.parse_qs(raw_q, keep_blank_values=True)


def _parse_hostport(hostport: str) -> tuple[str, int] | None:
    hostport = hostport.strip()
    if not hostport:
        return None
    try:
        parsed = urllib.parse.urlsplit("ss://x@" + hostport)
        return _valid_host_port(parsed.hostname, parsed.port)
    except Exception:
        return None


def _apply_transport(
    proxy: dict[str, Any],
    network: str,
    path: str = "",
    host: str = "",
    service_name: str = "",
    header_type: str = "",
    mode: str = "",
) -> bool:
    net = (network or "tcp").strip().lower()
    if net in {"tcp", "raw", "none"}:
        if header_type.lower() == "http":
            proxy["network"] = "http"
            opts: dict[str, Any] = {"method": "GET", "path": [path or "/"]}
            hs: dict[str, Any] = {}
            if host:
                hs["Host"] = [h.strip() for h in host.split(",") if h.strip()]
            if hs:
                opts["headers"] = hs
            proxy["http-opts"] = opts
        return True
    if net in {"ws", "websocket"}:
        proxy["network"] = "ws"
        ws_opts: dict[str, Any] = {"path": path or "/"}
        if host:
            ws_opts["headers"] = {"Host": host}
        proxy["ws-opts"] = ws_opts
        if mode == "httpupgrade":
            proxy["v2ray-http-upgrade"] = True
        return True
    if net in {"grpc", "gun"}:
        proxy["network"] = "grpc"
        proxy["grpc-opts"] = {"grpc-service-name": service_name or path or ""}
        return True
    if net in {"h2", "http"} and net == "h2":
        proxy["network"] = "h2"
        h2_opts: dict[str, Any] = {"path": path or "/"}
        if host:
            h2_opts["host"] = [h.strip() for h in host.split(",") if h.strip()]
        proxy["h2-opts"] = h2_opts
        return True
    if net in {"http", "h2"}:
        proxy["network"] = "http"
        opts = {"method": "GET", "path": [path or "/"]}
        hs = {}
        if host:
            hs["Host"] = [h.strip() for h in host.split(",") if h.strip()]
        if hs:
            opts["headers"] = hs
        proxy["http-opts"] = opts
        return True
    # kcp / quic / xhttp / splithttp are not representable reliably in Clash.
    return False


def _set_tls(proxy: dict[str, Any], sni: str, host: str, fp: str, alpn: str, server: str) -> None:
    proxy["tls"] = True
    servername = sni or host or server
    if servername:
        proxy["servername"] = servername
    proxy["skip-cert-verify"] = True
    if fp:
        proxy["client-fingerprint"] = fp
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]


def parse_ss(uri: str) -> dict[str, Any] | None:
    raw = uri[len("ss://") :]
    fragment = ""
    if "#" in raw:
        raw, fragment = raw.split("#", 1)
    fragment = urllib.parse.unquote(fragment)
    main, query = _split_query(raw)
    userinfo = ""
    hostport = ""
    if "@" in main:
        userinfo, hostport = main.rsplit("@", 1)
        ui = urllib.parse.unquote(userinfo)
        if ":" not in ui:
            decoded = b64decode_text(ui)
            if decoded and ":" in decoded:
                ui = decoded
        userinfo = ui
    else:
        decoded = b64decode_text(urllib.parse.unquote(main))
        if not decoded or "@" not in decoded:
            return None
        userinfo, hostport = decoded.rsplit("@", 1)
    if ":" not in userinfo:
        return None
    method, password = userinfo.split(":", 1)
    hp = _parse_hostport(hostport)
    if not hp or not method:
        return None
    server, port = hp
    name = clean_name(fragment, f"ss-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "ss",
        "server": server,
        "port": port,
        "cipher": method,
        "password": password,
        "udp": True,
    }
    plugin_raw = _q(query, "plugin")
    if plugin_raw:
        plugin_name = plugin_raw.split(";", 1)[0].lower()
        items = plugin_raw.split(";")
        opts: dict[str, str] = {}
        for item in items[1:]:
            if "=" in item:
                k, v = item.split("=", 1)
                opts[k.strip().lower()] = v.strip()
        if plugin_name in {"obfs-local", "simple-obfs", "obfs"}:
            proxy["plugin"] = "obfs"
            proxy["plugin-opts"] = {
                "mode": opts.get("obfs", "http"),
                **({"host": opts["obfs-host"]} if opts.get("obfs-host") else {}),
            }
        elif plugin_name == "v2ray-plugin":
            plugin_opts: dict[str, Any] = {
                "mode": opts.get("mode", "websocket"),
                "tls": "tls" in opts,
            }
            if opts.get("host"):
                plugin_opts["host"] = opts["host"]
            if opts.get("path"):
                plugin_opts["path"] = opts["path"]
            if opts.get("mux") == "0":
                plugin_opts["mux"] = False
            proxy["plugin"] = "v2ray-plugin"
            proxy["plugin-opts"] = plugin_opts
        else:
            return None
    proxy["_uri"] = uri
    return proxy


def parse_vmess(uri: str) -> dict[str, Any] | None:
    raw = uri[len("vmess://") :].strip()
    if "#" in raw and "@" not in raw:
        raw = raw.split("#", 1)[0]
    decoded = b64decode_text(raw)
    if not decoded:
        return None
    try:
        data = json.loads(decoded)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    hp = _valid_host_port(data.get("add"), data.get("port"))
    if not hp or not data.get("id"):
        return None
    server, port = hp
    name = clean_name(data.get("ps"), f"vmess-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "vmess",
        "server": server,
        "port": port,
        "uuid": str(data.get("id")),
        "alterId": int(data.get("aid") or 0),
        "cipher": str(data.get("scy") or data.get("security") or "auto"),
        "udp": True,
    }
    net = str(data.get("net") or "tcp").strip().lower()
    host = str(data.get("host") or "").strip()
    path = str(data.get("path") or "").strip()
    header_type = str(data.get("type") or "").strip()
    mode = "httpupgrade" if net in {"httpupgrade"} else ""
    transport = net
    if net in {"tcp", "raw", "none"}:
        transport = "tcp"
    if not _apply_transport(proxy, transport, path=path, host=host, header_type=header_type, mode=mode):
        return None
    tls = str(data.get("tls") or "").lower()
    if tls in {"tls", "true", "1", "reality"}:
        _set_tls(
            proxy,
            str(data.get("sni") or ""),
            host,
            str(data.get("fp") or "chrome"),
            str(data.get("alpn") or ""),
            server,
        )
    proxy["_uri"] = uri
    return proxy


def parse_vless(uri: str) -> dict[str, Any] | None:
    try:
        parts = urllib.parse.urlsplit(uri)
        hp = _valid_host_port(parts.hostname, parts.port)
    except Exception:
        return None
    if not hp or not parts.username:
        return None
    server, port = hp
    q = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    encryption = _q(q, "encryption", "none").lower()
    if encryption not in {"", "none"}:
        return None
    net = _q(q, "type", "tcp").lower()
    header_type = _q(q, "headerType").lower()
    path = urllib.parse.unquote(_q(q, "path"))
    host = urllib.parse.unquote(_q(q, "host"))
    service = urllib.parse.unquote(_q(q, "serviceName") or _q(q, "servicename"))
    mode = _q(q, "mode").lower()
    name = clean_name(urllib.parse.unquote(parts.fragment), f"vless-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "vless",
        "server": server,
        "port": port,
        "uuid": urllib.parse.unquote(parts.username),
        "udp": True,
    }
    flow = _q(q, "flow")
    if flow:
        proxy["flow"] = flow
    if net == "httpupgrade":
        mode = "httpupgrade"
        net = "ws"
    if not _apply_transport(proxy, net, path=path, host=host, service_name=service, header_type=header_type, mode=mode):
        return None
    security = _q(q, "security", "none").lower()
    sni = _q(q, "sni") or _q(q, "peer")
    fp = _q(q, "fp")
    alpn = _q(q, "alpn")
    if security in {"tls", "reality"}:
        _set_tls(proxy, sni, host, fp or "chrome", alpn, server)
    if security == "reality":
        pbk = _q(q, "pbk")
        if not pbk:
            return None
        proxy["reality-opts"] = {"public-key": pbk, "short-id": _q(q, "sid")}
    proxy["_uri"] = uri
    return proxy


def parse_trojan(uri: str) -> dict[str, Any] | None:
    try:
        parts = urllib.parse.urlsplit(uri)
        hp = _valid_host_port(parts.hostname, parts.port)
    except Exception:
        return None
    if not hp:
        return None
    server, port = hp
    password = urllib.parse.unquote(parts.username or "") or urllib.parse.unquote(parts.password or "")
    if not password:
        return None
    q = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    name = clean_name(urllib.parse.unquote(parts.fragment), f"trojan-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "trojan",
        "server": server,
        "port": port,
        "password": password,
        "udp": True,
        "skip-cert-verify": True,
    }
    sni = _q(q, "sni") or _q(q, "peer")
    if sni:
        proxy["sni"] = sni
    alpn = _q(q, "alpn")
    if alpn:
        proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    fp = _q(q, "fp")
    if fp:
        proxy["client-fingerprint"] = fp
    net = _q(q, "type", "tcp").lower()
    path = urllib.parse.unquote(_q(q, "path"))
    host = urllib.parse.unquote(_q(q, "host"))
    service = urllib.parse.unquote(_q(q, "serviceName") or _q(q, "servicename"))
    if net == "httpupgrade":
        net = "ws"
        proxy["v2ray-http-upgrade"] = True
    if net not in {"tcp", "raw", "none"}:
        if not _apply_transport(proxy, net, path=path, host=host, service_name=service):
            return None
    proxy["_uri"] = uri
    return proxy


def parse_hysteria2(uri: str) -> dict[str, Any] | None:
    try:
        parts = urllib.parse.urlsplit(uri)
        hp = _valid_host_port(parts.hostname, parts.port)
    except Exception:
        return None
    if not hp:
        return None
    server, port = hp
    username = urllib.parse.unquote(parts.username or "")
    pwd = urllib.parse.unquote(parts.password or "")
    password = username if not pwd else (username + ":" + pwd if username else pwd)
    if not password:
        q0 = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        password = _q(q0, "auth") or _q(q0, "password")
    if not password:
        return None
    q = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    name = clean_name(urllib.parse.unquote(parts.fragment), f"hy2-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "hysteria2",
        "server": server,
        "port": port,
        "password": password,
        "skip-cert-verify": True,
        "udp": True,
    }
    sni = _q(q, "sni") or _q(q, "peer")
    if sni:
        proxy["sni"] = sni
    up = _q(q, "upmbps") or _q(q, "up")
    down = _q(q, "downmbps") or _q(q, "down")
    if up:
        proxy["up"] = up if " " in up or "mbps" in up.lower() else f"{up} Mbps"
    if down:
        proxy["down"] = down if " " in down or "mbps" in down.lower() else f"{down} Mbps"
    obfs = _q(q, "obfs")
    if obfs:
        proxy["obfs"] = obfs
        obfs_pw = _q(q, "obfs-password") or _q(q, "obfs_password")
        if obfs_pw:
            proxy["obfs-password"] = obfs_pw
    proxy["_uri"] = uri
    return proxy


def parse_tuic(uri: str) -> dict[str, Any] | None:
    try:
        parts = urllib.parse.urlsplit(uri)
        hp = _valid_host_port(parts.hostname, parts.port)
    except Exception:
        return None
    if not hp:
        return None
    server, port = hp
    uuid = urllib.parse.unquote(parts.username or "")
    password = urllib.parse.unquote(parts.password or "")
    if not uuid or not password:
        return None
    q = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    name = clean_name(urllib.parse.unquote(parts.fragment), f"tuic-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "tuic",
        "server": server,
        "port": port,
        "uuid": uuid,
        "password": password,
        "udp": True,
        "skip-cert-verify": True,
        "congestion-controller": _q(q, "congestion_control") or _q(q, "congestion-controller") or "bbr",
        "udp-relay-mode": _q(q, "udp_relay_mode") or _q(q, "udp-relay-mode") or "native",
    }
    sni = _q(q, "sni")
    if sni:
        proxy["sni"] = sni
    alpn = _q(q, "alpn")
    proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()] if alpn else ["h3"]
    proxy["_uri"] = uri
    return proxy


def parse_anytls(uri: str) -> dict[str, Any] | None:
    try:
        parts = urllib.parse.urlsplit(uri)
        hp = _valid_host_port(parts.hostname, parts.port)
    except Exception:
        return None
    if not hp:
        return None
    server, port = hp
    password = urllib.parse.unquote(parts.username or "") or urllib.parse.unquote(parts.password or "")
    if not password:
        return None
    q = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    name = clean_name(urllib.parse.unquote(parts.fragment), f"anytls-{server}-{port}")
    proxy: dict[str, Any] = {
        "name": name,
        "type": "anytls",
        "server": server,
        "port": port,
        "password": password,
        "skip-cert-verify": True,
        "udp": True,
    }
    sni = _q(q, "sni") or _q(q, "peer")
    if sni:
        proxy["sni"] = sni
    fp = _q(q, "fp")
    if fp:
        proxy["client-fingerprint"] = fp
    proxy["_uri"] = uri
    return proxy


_PARSERS = {
    "ss": parse_ss,
    "vmess": parse_vmess,
    "vless": parse_vless,
    "trojan": parse_trojan,
    "hysteria2": parse_hysteria2,
    "hy2": parse_hysteria2,
    "tuic": parse_tuic,
    "anytls": parse_anytls,
}


def parse_uri_line(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line or line.startswith("#") or "://" not in line:
        return None
    scheme = line.split("://", 1)[0].strip().lower()
    parser = _PARSERS.get(scheme)
    if not parser:
        return None
    try:
        proxy = parser(line)
    except Exception:
        return None
    if not proxy:
        return None
    return proxy


def normalize_clash_proxy(raw: Any, source: str = "") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ptype = str(raw.get("type") or "").strip().lower()
    if ptype == "hy2":
        ptype = "hysteria2"
    if ptype not in SUPPORTED_TYPES:
        return None
    hp = _valid_host_port(raw.get("server"), raw.get("port"))
    if not hp:
        return None
    server, port = hp
    proxy = {str(k): v for k, v in raw.items() if not str(k).startswith("_")}
    proxy["name"] = clean_name(raw.get("name"), f"{ptype}-{server}-{port}")
    proxy["type"] = ptype
    proxy["server"] = server
    proxy["port"] = port
    network = str(proxy.get("network") or "tcp").strip().lower()
    if network in {"xhttp", "splithttp", "kcp", "quic"}:
        return None
    # Free nodes frequently use self-signed / expired certificates; allow them to pass testing.
    if ptype in {"trojan", "hysteria2", "tuic", "anytls"} or bool(proxy.get("tls")):
        proxy["skip-cert-verify"] = True
    if "alterId" in proxy:
        try:
            proxy["alterId"] = int(proxy["alterId"] or 0)
        except Exception:
            proxy["alterId"] = 0
    if ptype in {"vmess", "vless", "trojan", "ss", "hysteria2", "tuic", "anytls"}:
        proxy.setdefault("udp", True)
    return proxy


def _yaml_proxies(text: str) -> list[dict[str, Any]] | None:
    if yaml is None:
        return None
    stripped = text.lstrip("\ufeff \t\r\n")
    if "proxies:" not in stripped:
        return None
    try:
        data = yaml.safe_load(text)
    except Exception:
        return None
    if isinstance(data, dict):
        items = data.get("proxies")
    elif isinstance(data, list):
        items = data
    else:
        items = None
    if not isinstance(items, list):
        return None
    result: list[dict[str, Any]] = []
    for item in items:
        p = normalize_clash_proxy(item)
        if p:
            result.append(p)
    return result


def _uri_list(text: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for line in re.split(r"[\r\n]+", text):
        p = parse_uri_line(line)
        if p:
            result.append(p)
    return result


def extract_nodes(text: str, source: str = "") -> list[dict[str, Any]]:
    """Return normalized Clash proxy dicts from YAML, plain URI list or base64 subscription."""
    if not text:
        return []
    text = text.lstrip("\ufeff").strip()
    if not text:
        return []

    # 1) Clash / Mihomo YAML
    proxies = _yaml_proxies(text)
    if proxies is not None:
        return proxies

    # 2) Plain URI list (possibly with comment header)
    if "://" in text[:4000]:
        nodes = _uri_list(text)
        if nodes:
            return nodes

    # 3) Base64 subscription (V2RayN style); comments may be inside decoded text.
    decoded = b64decode_text(text)
    if decoded and "://" in decoded:
        nodes = _uri_list(decoded)
        if nodes:
            return nodes

    # 4) Last resort: YAML content with leading comments/blank lines
    if "proxies:" in text[:50000]:
        proxies = _yaml_proxies(text[text.find("proxies:") :])
        if proxies:
            return proxies
    return []


_META_KEYS = {
    "sub_tag", "country", "delay", "x-toolall-mihomo", "source", "origin",
    "link", "speed", "ping", "status", "tag", "tested", "test",
}
_CONNECTION_KEYS = {
    "type", "server", "port", "cipher", "password", "uuid", "alterId", "flow",
    "tls", "servername", "sni", "network", "ws-opts", "grpc-opts", "h2-opts",
    "http-opts", "reality-opts", "plugin", "plugin-opts", "obfs",
    "obfs-password", "auth", "auth-str", "up", "down", "encryption",
    "protocol", "protocol-param", "disable-sni", "reduce-rtt",
    "congestion-controller", "udp-relay-mode", "heartbeat-interval",
    "fingerprint", "alpn", "ports", "hop-interval",
    "idle-session-check-interval", "min-idle-session", "max-idle-session",
    "max-early-data", "early-data-header-name", "mtu", "udp-over-tcp-version",
}


def _identity_value(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key in sorted(value):
            cleaned = _identity_value(value[key])
            if cleaned not in (None, "", [], {}, False):
                out[str(key)] = cleaned
        return out
    if isinstance(value, list):
        return [_identity_value(item) for item in value if _identity_value(item) not in (None, "")]
    if isinstance(value, str):
        return value.strip()
    return value


def dedupe_key(proxy: dict[str, Any]) -> str:
    """Return a connection-identity key, ignoring labels and client tuning flags.

    Two entries that point at the same endpoint with the same credentials and
    transport configuration are duplicates even if their display name, source
    tag, xudp/packet-encoding flags or empty YAML defaults differ.
    """
    ptype = str(proxy.get("type") or "").strip().lower()
    if ptype == "hy2":
        ptype = "hysteria2"
    if ptype not in SUPPORTED_TYPES:
        cleaned = {
            k: v for k, v in proxy.items()
            if k != "name" and not str(k).startswith("_") and k not in _META_KEYS
        }
        return json.dumps(cleaned, ensure_ascii=False, sort_keys=True, default=str)

    p: dict[str, Any] = {}
    for key, value in proxy.items():
        if key in _CONNECTION_KEYS and key not in {
            "servername", "sni", "skip-cert-verify", "client-fingerprint",
            "udp", "xudp", "packet-encoding", "ip-version", "ipv6", "tfo",
            "mptcp", "smux", "interface-name", "routing-mark", "dialer-proxy",
        }:
            p[key] = value

    p["type"] = ptype
    p["server"] = _strip_brackets(str(proxy.get("server") or "")).strip().lower()
    try:
        p["port"] = int(proxy.get("port") or 0)
    except Exception:
        p["port"] = proxy.get("port")

    sni = proxy.get("servername") or proxy.get("sni")
    if proxy.get("tls"):
        p["tls"] = True
        if sni:
            p["sni"] = str(sni).strip().lower()
    else:
        for key in ("tls", "alpn", "reality-opts", "fingerprint"):
            p.pop(key, None)

    if p.get("network") in (None, "", "tcp"):
        p.pop("network", None)
    if p.get("alterId") in (0, "0", None, ""):
        p.pop("alterId", None)
    if p.get("flow") in ("", None):
        p.pop("flow", None)
    if p.get("encryption") in ("", None, "none"):
        p.pop("encryption", None)
    if p.get("cipher") in ("", None) and ptype == "vmess":
        p["cipher"] = "auto"
    if p.get("cipher") == "auto" and ptype == "vmess":
        p.pop("cipher", None)
    if not p.get("security") and not p.get("alpn"):
        p.pop("alpn", None)

    cleaned = _identity_value(p)
    return json.dumps(cleaned, ensure_ascii=False, sort_keys=True, default=str)


def make_unique_name(base: str, used: set[str]) -> str:
    base = clean_name(base)
    name = base
    idx = 2
    while name in used:
        suffix = f" #{idx}"
        name = (base[: max(1, 72 - len(suffix))] + suffix)
        idx += 1
    used.add(name)
    return name


def clash_proxy(proxy: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in proxy.items() if not str(k).startswith("_")}


def _host_url(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return "[" + host + "]"
    return host


def _first(v: Any, default: str = "") -> str:
    if isinstance(v, list) and v:
        return str(v[0])
    if v is None:
        return default
    return str(v)


def _ws_info(proxy: dict[str, Any]) -> tuple[str, str]:
    ws = proxy.get("ws-opts") or {}
    if not isinstance(ws, dict):
        return "", ""
    headers = ws.get("headers") or {}
    host = ""
    if isinstance(headers, dict):
        host = _first(headers.get("Host") or headers.get("host"))
    return str(ws.get("path") or ""), host


def _network_info(proxy: dict[str, Any]) -> tuple[str, str, str, str]:
    net = str(proxy.get("network") or "tcp").lower()
    path = ""
    host = ""
    service = ""
    if net == "ws":
        path, host = _ws_info(proxy)
    elif net == "grpc":
        service = str((proxy.get("grpc-opts") or {}).get("grpc-service-name") or "")
    elif net in {"h2", "http"}:
        opts = proxy.get(f"{net}-opts") or {}
        if isinstance(opts, dict):
            p = opts.get("path")
            path = _first(p)
            host = _first(opts.get("host"))
    return net, path, host, service


def _b64_std(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def proxy_to_uri(proxy: dict[str, Any]) -> str | None:
    """Convert a Clash proxy mapping to a share URI supported by v2rayN/Xray clients."""
    ptype = str(proxy.get("type") or "").lower()
    name = str(proxy.get("name") or "node")
    server = _strip_brackets(str(proxy.get("server") or ""))
    port = proxy.get("port")
    if not server or not port:
        return None
    host = _host_url(server)
    frag = urllib.parse.quote(name, safe="")

    origin = proxy.get("_uri")
    if origin and str(origin).split("://", 1)[0].lower() in URI_SCHEMES:
        base = str(origin).split("#", 1)[0]
        return base + "#" + frag

    try:
        if ptype == "vmess":
            cipher = str(proxy.get("cipher") or "auto")
            net = str(proxy.get("network") or "tcp").lower()
            n_path, n_host, n_service = "", "", ""
            if net == "ws":
                n_path, n_host = _ws_info(proxy)
            elif net == "grpc":
                n_service = str((proxy.get("grpc-opts") or {}).get("grpc-service-name") or "")
                net = "grpc"
            elif net in {"h2", "http"}:
                opts = proxy.get(f"{net}-opts") or {}
                if isinstance(opts, dict):
                    n_path = _first(opts.get("path"))
                    n_host = _first(opts.get("host"))
            data = {
                "v": "2",
                "ps": name,
                "add": server,
                "port": str(port),
                "id": str(proxy.get("uuid") or ""),
                "aid": str(proxy.get("alterId") or 0),
                "scy": cipher,
                "net": net if net != "tcp" else "tcp",
                "type": "none",
                "host": n_host,
                "path": n_service or n_path,
                "tls": "tls" if proxy.get("tls") else "",
                "sni": str(proxy.get("servername") or proxy.get("sni") or ""),
                "alpn": ",".join(proxy.get("alpn") or []),
                "fp": str(proxy.get("client-fingerprint") or ""),
            }
            return "vmess://" + _b64_std(json.dumps(data, ensure_ascii=False, separators=(",", ":")))

        if ptype == "vless":
            net, path, host_hdr, service = _network_info(proxy)
            params: list[tuple[str, str]] = [("encryption", "none")]
            security = "none"
            reality = proxy.get("reality-opts") or {}
            if isinstance(reality, dict) and reality.get("public-key"):
                security = "reality"
                params.append(("pbk", str(reality.get("public-key") or "")))
                params.append(("sid", str(reality.get("short-id") or "")))
            elif proxy.get("tls"):
                security = "tls"
            params.append(("security", security))
            if net not in {"tcp", "http"}:
                params.append(("type", net))
            elif net == "http" or proxy.get("network") == "http":
                params.append(("type", "tcp"))
                params.append(("headerType", "http"))
            else:
                params.append(("type", "tcp"))
            sni = str(proxy.get("servername") or proxy.get("sni") or "")
            if sni:
                params.append(("sni", sni))
            fp = str(proxy.get("client-fingerprint") or "")
            if fp:
                params.append(("fp", fp))
            if proxy.get("flow"):
                params.append(("flow", str(proxy.get("flow"))))
            if net == "ws":
                if path:
                    params.append(("path", path))
                if host_hdr:
                    params.append(("host", host_hdr))
            elif net == "grpc":
                if service:
                    params.append(("serviceName", service))
                if _first(proxy.get("grpc-opts", {}).get("mode") if isinstance(proxy.get("grpc-opts"), dict) else ""):
                    params.append(("mode", _first(proxy.get("grpc-opts", {}).get("mode"))))
            elif net == "http":
                if path:
                    params.append(("path", path))
                if host_hdr:
                    params.append(("host", host_hdr))
            elif net == "h2":
                if path:
                    params.append(("path", path))
                if host_hdr:
                    params.append(("host", host_hdr))
            alpn = proxy.get("alpn")
            if isinstance(alpn, list) and alpn:
                params.append(("alpn", ",".join(str(x) for x in alpn)))
            query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            auth = urllib.parse.quote(str(proxy.get("uuid") or ""), safe="")
            return f"vless://{auth}@{host}:{port}?{query}#{frag}"

        if ptype == "trojan":
            net, path, host_hdr, service = _network_info(proxy)
            params = []
            sni = str(proxy.get("sni") or proxy.get("servername") or "")
            if sni:
                params.append(("sni", sni))
            if net in {"ws", "grpc"}:
                params.append(("type", net))
                if net == "ws":
                    if path:
                        params.append(("path", path))
                    if host_hdr:
                        params.append(("host", host_hdr))
                elif service:
                    params.append(("serviceName", service))
            alpn = proxy.get("alpn")
            if isinstance(alpn, list) and alpn:
                params.append(("alpn", ",".join(str(x) for x in alpn)))
            if proxy.get("client-fingerprint"):
                params.append(("fp", str(proxy.get("client-fingerprint"))))
            query = ("?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)) if params else ""
            auth = urllib.parse.quote(str(proxy.get("password") or ""), safe="")
            return f"trojan://{auth}@{host}:{port}{query}#{frag}"

        if ptype == "ss":
            cipher = str(proxy.get("cipher") or "")
            password = str(proxy.get("password") or "")
            if not cipher:
                return None
            userinfo = _b64_std(cipher + ":" + password).rstrip("=")
            query = ""
            plugin = str(proxy.get("plugin") or "")
            popts = proxy.get("plugin-opts") if isinstance(proxy.get("plugin-opts"), dict) else {}
            if plugin == "obfs":
                parts = ["obfs-local", f"obfs={popts.get('mode', 'http')}"]
                if popts.get("host"):
                    parts.append(f"obfs-host={popts.get('host')}")
                query = "?" + urllib.parse.urlencode({"plugin": ";".join(parts)})
            return f"ss://{userinfo}@{host}:{port}{query}#{frag}"

        if ptype == "hysteria2":
            params = []
            sni = str(proxy.get("sni") or "")
            if sni:
                params.append(("sni", sni))
            params.append(("insecure", "1"))
            if proxy.get("obfs"):
                params.append(("obfs", str(proxy.get("obfs"))))
                if proxy.get("obfs-password"):
                    params.append(("obfs-password", str(proxy.get("obfs-password"))))
            query = "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            auth = urllib.parse.quote(str(proxy.get("password") or ""), safe="")
            return f"hysteria2://{auth}@{host}:{port}{query}#{frag}"

        if ptype == "tuic":
            params = []
            if proxy.get("sni"):
                params.append(("sni", str(proxy.get("sni"))))
            params.append(("alpn", ",".join(str(x) for x in (proxy.get("alpn") or ["h3"]))))
            if proxy.get("congestion-controller"):
                params.append(("congestion_control", str(proxy.get("congestion-controller"))))
            if proxy.get("udp-relay-mode"):
                params.append(("udp_relay_mode", str(proxy.get("udp-relay-mode"))))
            params.append(("allow_insecure", "1"))
            query = "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            auth = urllib.parse.quote(str(proxy.get("uuid") or ""), safe="") + ":" + urllib.parse.quote(str(proxy.get("password") or ""), safe="")
            return f"tuic://{auth}@{host}:{port}{query}#{frag}"

        if ptype == "anytls":
            params = []
            if proxy.get("sni"):
                params.append(("sni", str(proxy.get("sni"))))
            params.append(("insecure", "1"))
            query = "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            auth = urllib.parse.quote(str(proxy.get("password") or ""), safe="")
            return f"anytls://{auth}@{host}:{port}{query}#{frag}"
    except Exception:
        return None
    return None
