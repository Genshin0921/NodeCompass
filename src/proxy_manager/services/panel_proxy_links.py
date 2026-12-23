from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from proxy_manager.services.geoip import normalize_ip, public_ip


LIVE_ROUTE_NOTE = "配置代理来自运行中路由核对，限已核对的公网 TLS 场景。"


@dataclass(frozen=True)
class PanelProxyLink:
    client: str
    tag: str
    usage: str
    usage_detail: str
    usage_bytes: int | None
    verification_note: str = ""
    protocol: str = ""
    port: int = 0
    source: str = "verified"

    @property
    def sortable_usage(self):
        return None if is_relay_client(self.client) else self.usage_bytes


def is_relay_client(name):
    return "".join(name.split()).casefold() == "中转vps"


def unique_proxy_links(data, geo_result, usage, total_bytes, *, verification_note=""):
    if data is None or geo_result is None or geo_result.status != "ok":
        return {}
    matches = defaultdict(list)
    for client in data.rows:
        if geo_result.users.get(client.record_id) != client.name:
            continue
        finding = geo_result.rows.get(client.record_id)
        ip = normalize_ip(finding.ip) if finding and (finding.status == "located" or finding.source == "config") else None
        if not public_ip(ip):
            continue
        parts = client.name.split("-", 2)
        tag = "-".join(parts[:2]) if len(parts) >= 2 and all(parts[:2]) else client.name
        value, detail = usage(client)
        total = total_bytes(client)
        source = {"config": "配置地址，实时路由待核对", "cache": "上次核对的缓存"}.get(finding.source, "")
        if finding.checked:
            source += datetime.fromtimestamp(finding.checked).strftime(" 核对于 %Y-%m-%d %H:%M:%S")
        if finding.source == "config":
            value, detail, total = "—", "核实路由后显示流量", -1
        note = "\n".join(filter(None, (verification_note, source, LIVE_ROUTE_NOTE if finding.live_only else "")))
        matches[str(ip)].append(PanelProxyLink(client.name, tag, value, detail,
                                               total if total >= 0 else None, note, finding.protocol,
                                               finding.port, finding.source))
    result = {}
    for ip, links in matches.items():
        if len(links) == 1:
            result[ip] = links[0]
        elif all(link.protocol and link.port for link in links):
            endpoints = defaultdict(list)
            for link in links:
                endpoints[(ip, link.protocol, link.port)].append(link)
            result.update({key: values[0] for key, values in endpoints.items() if len(values) == 1})
    return result


def match_proxy_rows(rows, links):
    """Disambiguate shared addresses in both directions, before applying UI filters."""
    groups = defaultdict(list)
    for row in rows:
        ip = normalize_ip(row.address)
        if ip is not None:
            groups[str(ip)].append(row)
    resolved = {}
    for ip, group in groups.items():
        link = links.get(ip)
        if link and len(group) == 1:
            resolved[id(group[0])] = link
            continue
        candidates = defaultdict(list)
        for row in group:
            for protocol, port in (("http", row.port_http), ("socks", row.port_socks)):
                if not port:
                    continue
                if link and (link.protocol, link.port) == (protocol, port):
                    candidates[link].append(row)
                elif (ip, protocol, port) in links:
                    candidates[links[ip, protocol, port]].append(row)
        by_row = defaultdict(list)
        for candidate, targets in candidates.items():
            for row in targets:
                by_row[id(row)].append(candidate)
        for key, options in by_row.items():
            if len(options) == 1 and len(candidates[options[0]]) == 1:
                resolved[key] = options[0]
    return resolved
