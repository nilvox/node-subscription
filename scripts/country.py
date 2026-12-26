#!/usr/bin/env python3
"""Country detection, flag lookup and @yudievilla display naming for proxy nodes."""

from __future__ import annotations

import concurrent.futures
import json
import re
import socket
import urllib.request
from typing import Any

# ISO 3166-1 alpha-2 codes commonly seen in free-node lists.  Extra codes are
# harmless: an unknown code simply gets the UN fallback during naming.
COUNTRY_CODES = set("""
AD AE AF AG AI AL AM AO AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM
FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS
IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML
MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN
PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG
TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())

CN_NAMES = {
    "美国": "US", "香港": "HK", "中国香港": "HK", "澳门": "MO", "中国澳门": "MO",
    "台湾": "TW", "中国台湾": "TW", "日本": "JP", "新加坡": "SG", "狮城": "SG",
    "韩国": "KR", "南韩": "KR", "英国": "GB", "德国": "DE", "法国": "FR",
    "荷兰": "NL", "加拿大": "CA", "澳大利亚": "AU", "澳洲": "AU", "俄罗斯": "RU",
    "俄国": "RU", "印度": "IN", "土耳其": "TR", "巴西": "BR", "意大利": "IT",
    "西班牙": "ES", "瑞士": "CH", "瑞典": "SE", "芬兰": "FI", "挪威": "NO",
    "丹麦": "DK", "波兰": "PL", "乌克兰": "UA", "伊朗": "IR", "阿联酋": "AE",
    "迪拜": "AE", "越南": "VN", "泰国": "TH", "马来西亚": "MY", "大马": "MY",
    "菲律宾": "PH", "印尼": "ID", "印度尼西亚": "ID", "阿根廷": "AR", "智利": "CL",
    "墨西哥": "MX", "南非": "ZA", "以色列": "IL", "沙特": "SA", "奥地利": "AT",
    "比利时": "BE", "爱尔兰": "IE", "葡萄牙": "PT", "希腊": "GR", "匈牙利": "HU",
    "捷克": "CZ", "罗马尼亚": "RO", "保加利亚": "BG", "塞尔维亚": "RS", "白俄罗斯": "BY",
    "哈萨克斯坦": "KZ", "蒙古": "MN", "新西兰": "NZ", "埃及": "EG", "尼日利亚": "NG",
    "哥伦比亚": "CO", "秘鲁": "PE", "委内瑞拉": "VE", "巴基斯坦": "PK", "孟加拉": "BD",
    "孟加拉国": "BD", "斯里兰卡": "LK", "尼泊尔": "NP", "柬埔寨": "KH", "老挝": "LA",
    "缅甸": "MM", "文莱": "BN", "卡塔尔": "QA", "科威特": "KW", "阿曼": "OM",
    "巴林": "BH", "伊拉克": "IQ", "格鲁吉亚": "GE", "亚美尼亚": "AM", "阿塞拜疆": "AZ",
    "摩尔多瓦": "MD", "立陶宛": "LT", "拉脱维亚": "LV", "爱沙尼亚": "EE", "斯洛伐克": "SK",
    "斯洛文尼亚": "SI", "克罗地亚": "HR", "波黑": "BA", "阿尔巴尼亚": "AL", "北马其顿": "MK",
    "塞浦路斯": "CY", "马耳他": "MT", "卢森堡": "LU", "冰岛": "IS", "摩洛哥": "MA",
    "阿尔及利亚": "DZ", "突尼斯": "TN", "肯尼亚": "KE", "埃塞俄比亚": "ET", "加纳": "GH",
    "洛杉矶": "US", "硅谷": "US", "圣何塞": "US", "纽约": "US", "西雅图": "US",
    "芝加哥": "US", "达拉斯": "US", "亚特兰大": "US", "迈阿密": "US", "凤凰城": "US",
    "东京": "JP", "大阪": "JP", "埼玉": "JP", "首尔": "KR", "伦敦": "GB", "曼彻斯特": "GB",
    "法兰克福": "DE", "柏林": "DE", "巴黎": "FR", "阿姆斯特丹": "NL", "悉尼": "AU",
    "墨尔本": "AU", "多伦多": "CA", "温哥华": "CA", "莫斯科": "RU", "迪拜": "AE",
}
_CN_NAMES_SORTED = sorted(CN_NAMES.items(), key=lambda kv: -len(kv[0]))
_FLAG_RE = re.compile("[\U0001F1E6-\U0001F1FF]{2}")
_CODE_RE = re.compile(r"(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])")


def flag_emoji(code: str) -> str:
    code = (code or "").upper()
    if len(code) != 2 or not code.isalpha():
        return "🏳️"
    return chr(0x1F1E6 + ord(code[0]) - 65) + chr(0x1F1E6 + ord(code[1]) - 65)


def code_from_flag(value: str) -> str:
    return chr(ord(value[0]) - 0x1F1E6 + 65) + chr(ord(value[1]) - 0x1F1E6 + 65)


def detect_country_from_name(name: str) -> str | None:
    text = str(name or "")
    if not text:
        return None
    # 1) Explicit regional-indicator flag emoji.
    for match in _FLAG_RE.finditer(text):
        code = code_from_flag(match.group(0))
        if code in COUNTRY_CODES:
            return code
    # 2) Chinese country/city names (longest names first).
    found: list[tuple[int, str]] = []
    for cn, code in _CN_NAMES_SORTED:
        pos = text.find(cn)
        if pos >= 0:
            found.append((pos, code))
    if found:
        return min(found, key=lambda item: item[0])[1]
    # 3) Uppercase ISO alpha-2 country codes, e.g. US-VLESS or HK_01.
    for match in _CODE_RE.finditer(text):
        code = match.group(1)
        if code in COUNTRY_CODES:
            return code
    return None


def _resolve_ip(server: str) -> str | None:
    server = str(server or "").strip().strip("[]")
    if not server:
        return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", server) or ":" in server:
        return server
    try:
        return socket.gethostbyname(server)
    except Exception:  # noqa: BLE001
        return None


def _geo_batch(ips: list[str]) -> dict[str, str]:
    if not ips:
        return {}
    result: dict[str, str] = {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for start in range(0, len(ips), 100):
        chunk = ips[start : start + 100]
        body = json.dumps(chunk).encode("utf-8")
        req = urllib.request.Request(
            "http://ip-api.com/batch?fields=status,countryCode,query",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "node-subscription/1.0"},
            method="POST",
        )
        try:
            with opener.open(req, timeout=15) as resp:
                rows = json.loads(resp.read(2 * 1024 * 1024))
        except Exception:  # noqa: BLE001
            return result
        if not isinstance(rows, list):
            return result
        for row in rows:
            if isinstance(row, dict) and row.get("status") == "success":
                code = str(row.get("countryCode") or "").upper()
                if code in COUNTRY_CODES:
                    result[str(row.get("query") or "")] = code
        if start + 100 < len(ips):
            import time

            time.sleep(4.1)  # ip-api batch endpoint: max 15 requests/minute.
    return result


def resolve_country_codes(proxies: list[dict[str, Any]]) -> dict[str, str]:
    """Return a server -> ISO country code mapping.

    Country hints in node names come first.  Unknown servers are resolved to IPs
    and looked up with ip-api's batch endpoint; failures are non-fatal.
    """
    by_server: dict[str, str] = {}
    unknown: set[str] = set()
    for proxy in proxies:
        server = str(proxy.get("server") or "")
        if not server:
            continue
        if server in by_server:
            continue
        code = detect_country_from_name(str(proxy.get("name") or ""))
        if code:
            by_server[server] = code
        else:
            unknown.add(server)

    if unknown:
        ip_for_server: dict[str, str] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            for server, ip in zip(sorted(unknown), pool.map(_resolve_ip, sorted(unknown))):
                if ip:
                    ip_for_server[server] = ip
        geo = _geo_batch(sorted(set(ip_for_server.values())))
        for server, ip in ip_for_server.items():
            if ip in geo:
                by_server[server] = geo[ip]
    return by_server


def assign_display_names(proxies: list[dict[str, Any]], prefix: str = "@yudievilla") -> dict[str, int]:
    """Rename proxies to '@yudievilla <flag> <CODE>-<seq>' and return country counts."""
    codes_by_server = resolve_country_codes(proxies)
    counters: dict[str, int] = {}
    counts: dict[str, int] = {}
    for proxy in proxies:
        server = str(proxy.get("server") or "")
        code = (
            codes_by_server.get(server)
            or detect_country_from_name(str(proxy.get("name") or ""))
            or "UN"
        )
        counters[code] = counters.get(code, 0) + 1
        width = 2 if counters[code] < 100 else 3
        proxy["name"] = f"{prefix} {flag_emoji(code)} {code}-{counters[code]:0{width}d}"
        counts[code] = counts.get(code, 0) + 1
    return counts
