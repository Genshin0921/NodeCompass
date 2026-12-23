"""Create a client after verifying its dedicated Xray route on the running core."""
from copy import deepcopy
from dataclasses import dataclass, field
from ipaddress import ip_address
import json
from os import fsync
import re
from secrets import token_hex
from urllib.parse import quote
from uuid import uuid4

import httpx

from proxy_manager.provider.panel_client import PanelError, _get_json, parse_status
from proxy_manager.security.dpapi import PasswordProtectionError, protect_password, unprotect_password
from proxy_manager.services.panel_geo import PROBES, ReadError, panel_read


MAX_TEMPLATE = 8 * 1024 * 1024
DEFAULT_OUTBOUND_TEST_URL = "https://www.google.com/generate_204"
READ_RETRY_ERRORS = {"timeout", "network"}
XTLS_VISION = "xtls-rprx-vision"
CLIENT_PROTOCOLS = {"vless", "vmess", "trojan", "shadowsocks"}
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}")
HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


class ProvisionError(PanelError):
    def __init__(self, stage, reason, detail=None):
        self.stage = stage
        self.detail = detail
        super().__init__(reason)


def _read(call):
    """Retry a transient read once, without reissuing a configuration or client write."""
    try:
        return call()
    except PanelError as error:
        if str(error) not in READ_RETRY_ERRORS:
            raise
    return call()



@dataclass(frozen=True)
class Inbound:
    id: int
    tag: str
    remark: str
    protocol: str
    tls_flow_capable: bool = False

    @property
    def supports_vision(self):
        return self.protocol == "vless" and self.tls_flow_capable


@dataclass(frozen=True)
class ProxyEndpoint:
    protocol: str
    address: str
    port: int
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    @classmethod
    def from_saved(cls, row, protocol):
        port = row.port_socks if protocol == "socks" else row.port_http
        try:
            password = unprotect_password(row.password_encrypted) or ""
        except PasswordProtectionError:
            raise PanelError("proxy_credentials") from None
        return cls(protocol, row.address, port, row.username or "", password)

    def outbound(self, tag):
        try:
            ip_address(self.address)
            valid_address = "%" not in self.address
        except ValueError:
            valid_address = bool(HOSTNAME.fullmatch(self.address))
        if (self.protocol not in {"http", "socks"} or not valid_address
                or type(self.port) is not int or not 1 <= self.port <= 65535
                or bool(self.username) != bool(self.password)
                or not all(len(v) <= 512 and (not v or v.isprintable()) for v in (self.username, self.password))):
            raise PanelError("proxy_input")
        server = {"address": self.address, "port": self.port}
        if self.username:
            server["users"] = [{"user": self.username, "pass": self.password}]
        return {"tag": tag, "protocol": self.protocol, "settings": {"servers": [server]}}


@dataclass(frozen=True)
class ClientDraft:
    name: str
    inbound: Inbound
    endpoint: ProxyEndpoint
    group: str = ""
    comment: str = ""
    reset_day: int = 1
    flow: str = ""

    def objects(self):
        if (not SAFE_NAME.fullmatch(self.name) or self.name.lower() in {"direct", "blocked", "block"}
                or type(self.reset_day) is not int or not 1 <= self.reset_day <= 31
                or not all(len(v) <= 256 and (not v or v.isprintable()) for v in (self.group, self.comment))
                or self.flow not in {"", XTLS_VISION}
                or (self.flow and not self.inbound.supports_vision)):
            raise PanelError("client_input")
        tag = "nc-" + self.name
        rule = {"type": "field", "user": [self.name], "inboundTag": [self.inbound.tag], "outboundTag": tag}
        client = {
            "email": self.name, "subId": token_hex(8), "enable": True, "group": self.group, "comment": self.comment,
            "trafficReset": "monthly", "trafficResetDay": self.reset_day,
        }
        if self.inbound.protocol in {"vless", "vmess"}:
            client["id"] = str(uuid4())
        if self.flow:
            client["flow"] = self.flow
        return self.endpoint.outbound(tag), rule, client


@dataclass(frozen=True)
class ProvisionedClient:
    sub_id: str = field(repr=False)


@dataclass(frozen=True)
class Template:
    config: dict = field(repr=False)
    test_url: str = field(repr=False)


def _object(response):
    if not isinstance(response, dict) or response.get("success") is not True or "obj" not in response:
        raise PanelError("response")
    return response["obj"]


def fetch_inbounds(credentials, *, transport=None, session=None):
    raw = _object(_read(lambda: _get_json(
        credentials, "inbounds/options", transport=transport, session=session, max_bytes=1024 * 1024,
    )))
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise PanelError("response")
    inbounds = []
    for row in raw:
        ident, tag, protocol = row.get("id"), row.get("tag"), row.get("protocol")
        if (row.get("enable") is True and row.get("nodeId") is None and protocol in CLIENT_PROTOCOLS
                and type(ident) is int and ident > 0 and isinstance(tag, str) and 0 < len(tag) <= 512
                and tag.isprintable()):
            remark = row.get("remark")
            inbounds.append(Inbound(ident, tag, remark[:100] if isinstance(remark, str) else tag,
                                    protocol, row.get("tlsFlowCapable") is True))
    if len({row.id for row in inbounds}) != len(inbounds) or len({row.tag for row in inbounds}) != len(inbounds):
        raise PanelError("response")
    return tuple(inbounds)


def _template(credentials, session):
    payload = _read(lambda: _get_json(
        credentials, "xray/", method="POST", session=session, max_bytes=MAX_TEMPLATE, allow_gzip=True,
    ))
    if isinstance(payload, dict) and payload.get("success") is False:
        raise PanelError("template_rejected")
    obj = _object(payload)
    # Some panel builds encode the whole response object as JSON, independently
    # of how the template inside it is encoded.
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except (ValueError, RecursionError):
            raise PanelError("template_envelope") from None
    if not isinstance(obj, dict):
        raise PanelError("template_envelope")
    config = obj.get("xraySetting")
    test_url = obj.get("outboundTestUrl", "")
    if not isinstance(test_url, str):
        raise PanelError("template_test_url")
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except (ValueError, RecursionError):
            raise PanelError("template_json") from None
    if not isinstance(config, dict):
        raise PanelError("template_json")
    return Template(config, test_url or DEFAULT_OUTBOUND_TEST_URL)


def _with_route(before, outbound, rule):
    config = deepcopy(before.config)
    outbounds, routing = config.get("outbounds"), config.get("routing")
    rules = routing.get("rules") if isinstance(routing, dict) else None
    if (not isinstance(outbounds, list) or not outbounds or not isinstance(rules, list)
            or not all(isinstance(item, dict) for item in [*outbounds, *rules])
            or routing.get("script")):
        raise PanelError("template")
    tag = outbound["tag"]
    name = rule["user"][0]
    if any(str(item.get("tag", "")).casefold() == tag.casefold() for item in outbounds):
        raise PanelError("conflict")
    for item in rules:
        users = item.get("user") or []
        if not isinstance(users, list) or not all(isinstance(user, str) for user in users):
            raise PanelError("template")
        if any(user.casefold() == name.casefold() for user in users):
            raise PanelError("conflict")
    outbounds.append(outbound)

    # Place the new rule before a simple terminal direct catch-all, preserving
    # every preceding block/exception. Other rules keep their existing priority.
    insert_at = len(rules)
    if rules:
        last = rules[-1]
        direct_tags = {item["tag"] for item in outbounds
                       if item.get("protocol") == "freedom" and isinstance(item.get("tag"), str)}
        last_tag, network = last.get("outboundTag"), last.get("network", "")
        simple_fields = {"type", "ruleTag", "outboundTag", "network", "inboundTag"}
        scope = last.get("inboundTag")
        if (set(last) <= simple_fields and isinstance(last_tag, str) and last_tag in direct_tags
                and isinstance(network, str) and network in {"", "tcp,udp", "udp,tcp"}
                and (not scope or isinstance(scope, list) and rule["inboundTag"][0] in scope)):
            insert_at -= 1
    rules.insert(insert_at, rule)
    return Template(config, before.test_url)


def _save_template(credentials, template, session):
    payload = _get_json(credentials, "xray/update", method="POST", session=session, data={
        "xraySetting": json.dumps(template.config, ensure_ascii=False, allow_nan=False),
        "outboundTestUrl": template.test_url,
    })
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise PanelError("config_save")


def _backup(directory, template, *, snapshot=None):
    try:
        payload = {"xraySetting": template.config, "outboundTestUrl": template.test_url}
        action = "create"
        if snapshot is not None:
            payload["snapshot"] = snapshot
            action = "rename"
        content = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        encrypted = protect_password(content)
        folder = directory / "panel-config-backups"
        folder.mkdir(exist_ok=True)
        with (folder / f"before-{action}-{uuid4().hex}.dpapi").open("xb") as stream:
            stream.write(encrypted)
            stream.flush()
            fsync(stream.fileno())
    except (OSError, ValueError, PasswordProtectionError):
        raise PanelError("backup") from None


def _verify_route(credentials, draft, tag, session):
    _verify_user_route(credentials, draft.name, draft.inbound.tag, tag, session)


def _verify_user_route(credentials, name, inbound, tag, session):
    for ip in PROBES:
        context = {
            "ip": ip, "port": "443", "network": "tcp", "protocol": "tls",
            "email": name, "inboundTag": inbound,
        }
        result = _read(lambda: panel_read(credentials, "xray/routeTest", session=session, data=context))
        if not isinstance(result, dict) or result.get("outboundTag") != tag:
            raise PanelError("routing")


def _client_record(credentials, name, session):
    rows = _read(lambda: panel_read(credentials, "clients/list", session=session))
    if (not isinstance(rows, list) or
            not all(isinstance(row, dict) and isinstance(row.get("email"), str) for row in rows)):
        raise PanelError("response")
    return next((row for row in rows if row["email"].casefold() == name.casefold()), None)


def _client_details(credentials, name, session):
    if not SAFE_NAME.fullmatch(name):
        raise PanelError("client_input")
    path = "clients/get/" + quote(name, safe="")
    obj = _object(_read(lambda: _get_json(credentials, path, session=session, max_bytes=512 * 1024)))
    if not isinstance(obj, dict) or not isinstance(obj.get("client"), dict):
        raise PanelError("client_unverified")
    return obj["client"], obj.get("inboundIds")


def _rollback(credentials, before, planned, session):
    try:
        current = _template(credentials, session)
        if current == before:
            return True
        if current != planned:
            return False
        _save_template(credentials, before, session)
        return _template(credentials, session) == before
    except (PanelError, ReadError):
        return False


def provision_client(credentials, draft, directory, *, transport=None):
    """No automatic write retries; only revert our exact template before creation is known."""
    outbound, rule, client = draft.objects()
    timeout = httpx.Timeout(7, connect=4)
    with httpx.Client(timeout=timeout, verify=True, follow_redirects=False, trust_env=False, transport=transport) as session:
        stage = "status"
        try:
            status = parse_status(_read(lambda: _get_json(credentials, "server/status", session=session)))
            if (status.panel_version or "").lstrip("vV") != "3.7.0":
                raise PanelError("panel_version")
            stage = "inbound"
            if draft.inbound not in fetch_inbounds(credentials, session=session):
                raise PanelError("inbound_changed")
            stage = "roster"
            if _client_record(credentials, draft.name, session) is not None:
                raise PanelError("conflict")
            stage = "template"
            before = _template(credentials, session)
            planned = _with_route(before, outbound, rule)
            stage = "backup"
            _backup(directory, before)
            stage = "template"
            if _template(credentials, session) != before:
                raise PanelError("config_changed")
        except (PanelError, ReadError) as error:
            reason = "response" if isinstance(error, ReadError) else str(error)
            raise ProvisionError(stage, reason) from None

        try:
            _save_template(credentials, planned, session)
        except PanelError as error:
            detail = str(error)
            rolled_back = detail == "config_save" and _rollback(credentials, before, planned, session)
            raise ProvisionError("save", "route_rolled_back" if rolled_back else "review_required", detail) from None

        stage = "template"
        try:
            if _template(credentials, session) != planned:
                raise PanelError("config_changed")
            stage = "route"
            _verify_route(credentials, draft, outbound["tag"], session)
        except (PanelError, ReadError) as error:
            reason = "route_rolled_back" if _rollback(credentials, before, planned, session) else "review_required"
            raise ProvisionError(stage, reason, str(error)) from None

        stage = "roster"
        try:
            if _client_record(credentials, draft.name, session) is not None:
                raise PanelError("conflict")
            stage = "create"
            result = _get_json(credentials, "clients/add", method="POST", session=session,
                               json_body={"client": client, "inboundIds": [draft.inbound.id]})
            if isinstance(result, dict) and result.get("success") is False:
                absent = _client_record(credentials, draft.name, session) is None
                reason = ("client_rolled_back" if absent and _rollback(credentials, before, planned, session)
                          else "review_required")
                raise ProvisionError("create", reason, "client_rejected")
            stage = "receipt"
            if not isinstance(result, dict) or result.get("success") is not True:
                raise PanelError("client_unverified")
            record, inbound_ids = _client_details(credentials, draft.name, session)
            if (record.get("email") != draft.name or record.get("subId") != client["subId"]
                    or record.get("enable") is not True or inbound_ids != [draft.inbound.id]
                    or record.get("trafficReset") != "monthly"
                    or record.get("trafficResetDay") != draft.reset_day
                    or (record.get("flow") or "") != draft.flow
                    or (record.get("group") or "") != draft.group
                    or (record.get("comment") or "") != draft.comment):
                raise PanelError("client_unverified")
            stage = "template"
            if _template(credentials, session) != planned:
                raise PanelError("config_changed")
            stage = "route"
            _verify_route(credentials, draft, outbound["tag"], session)
        except ProvisionError:
            raise
        except (PanelError, ReadError) as error:
            raise ProvisionError(stage, "review_required", str(error)) from None
        return ProvisionedClient(client["subId"])
