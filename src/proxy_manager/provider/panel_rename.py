"""Rename one 3.7.0 client in place. Never retry writes or reset traffic."""
from copy import deepcopy
from urllib.parse import quote

import httpx

from .panel_client import PanelError, _get_json, parse_status
from .panel_provision import (
    SAFE_NAME, Template, _backup, _client_details, _client_record, _read, _rollback,
    _save_template, _template, _verify_user_route, fetch_inbounds,
)
from proxy_manager.services.panel_geo import ReadError


def check_names(old, new):
    if (not SAFE_NAME.fullmatch(old) or not SAFE_NAME.fullmatch(new)
            or new.casefold() in {old.casefold(), "direct", "blocked", "block"}):
        raise PanelError("rename_name")


def plan_routes(before, old, new, inbound):
    """Keep both names routable until the panel confirms the in-place update."""
    check_names(old, new)
    bridge = deepcopy(before.config)
    routing = bridge.get("routing")
    outbounds = bridge.get("outbounds")
    if (not isinstance(routing, dict) or routing.get("script") or routing.get("balancers")
            or not isinstance(outbounds, list) or not isinstance(routing.get("rules"), list)):
        raise PanelError("rename_route")
    rules = routing["rules"]
    matches = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise PanelError("rename_route")
        users = rule.get("user", [])
        if not isinstance(users, list) or not all(isinstance(v, str) for v in users):
            raise PanelError("rename_route")
        if new.casefold() in {v.casefold() for v in users}:
            raise PanelError("rename_conflict")
        if old.casefold() in {v.casefold() for v in users}:
            if users != [old] or rule.get("inboundTag") not in (None, [], [inbound]):
                raise PanelError("rename_route")
            matches.append(rule)
    tags = {rule.get("outboundTag") for rule in matches if isinstance(rule.get("outboundTag"), str)}
    if len(tags) != 1:
        raise PanelError("rename_route")
    tag = tags.pop()
    if (not tag or any(r.get("outboundTag") != tag for r in matches)
            or any(r.get("outboundTag") == tag and r not in matches for r in rules)
            or not all(isinstance(o, dict) for o in outbounds)):
        raise PanelError("rename_route")
    targets = [o for o in outbounds if o.get("tag") == tag]
    if len(targets) != 1 or targets[0].get("protocol") not in ("http", "socks"):
        raise PanelError("rename_route")
    new_tag = ("nc-" if tag.startswith("nc-") else "") + new
    if any(str(o.get("tag", "")).casefold() == new_tag.casefold() for o in outbounds):
        raise PanelError("rename_conflict")
    for r in matches:
        r["user"] = [old, new]
        r["outboundTag"] = new_tag
    targets[0]["tag"] = new_tag

    def referenced(value):
        if isinstance(value, dict):
            return any(referenced(v) for k, v in value.items() if k not in {"user", "pass", "password"})
        if isinstance(value, list):
            return any(referenced(v) for v in value)
        return value == tag

    # Reject other tag references such as chained outbounds.
    final = deepcopy(bridge)
    for rule in final["routing"]["rules"]:
        if rule.get("outboundTag") == new_tag:
            if rule.get("user") != [old, new]:
                raise PanelError("rename_conflict")
            rule["user"] = [new]
    if referenced(final):
        raise PanelError("rename_route")
    return Template(bridge, before.test_url), Template(final, before.test_url), new_tag


def _traffic(credentials, name, session):
    path = "clients/traffic/" + quote(name, safe="")
    result = _read(lambda: _get_json(credentials, path, session=session))
    if not isinstance(result, dict) or result.get("success") is not True:
        raise PanelError("rename_stats")
    row = result.get("obj")
    if row is not None and (not isinstance(row, dict) or row.get("email") != name
                            or any(type(row.get(k)) is not int or row[k] < 0 for k in ("up", "down", "id"))):
        raise PanelError("rename_stats")
    return row


def _body(record, name):
    # GET returns the database id as id and the protocol UUID as uuid.
    data = dict(record, email=name)
    # 3X-UI 3.7.0 stores allowedIPs as CSV but accepts a string array on update.
    allowed = data.pop("allowedIPs", None)
    if allowed is not None:
        if isinstance(allowed, str):
            allowed = allowed.split(",")
        if not isinstance(allowed, list) or not all(isinstance(v, str) for v in allowed):
            raise PanelError("rename_identity")
        entries = [v.strip() for v in allowed if v.strip()]
        if entries:
            data["allowedIPs"] = entries
    data.pop("id", None)
    data.pop("updatedAt", None)
    if "uuid" in data:
        data["id"] = data.pop("uuid")
    if "createdAt" in data:
        data["created_at"] = data.pop("createdAt")
    return data


def rename_client(credentials, selected, new, directory, *, transport=None):
    old = selected.name
    check_names(old, new)
    with httpx.Client(timeout=httpx.Timeout(7, connect=4), verify=True, follow_redirects=False,
                      trust_env=False, transport=transport) as session:
        status = parse_status(_get_json(credentials, "server/status", session=session))
        if (status.panel_version or "").lstrip("vV") != "3.7.0":
            raise PanelError("panel_version")
        record, ids = _client_details(credentials, old, session)
        if (record.get("email") != old or not record.get("subId") or not record.get("id")
                or selected.sub_id and selected.sub_id != record["subId"]
                or selected.record_id and selected.record_id != record["id"]
                or not isinstance(ids, list) or len(ids) != 1):
            raise PanelError("rename_identity")
        inbound = next((i for i in fetch_inbounds(credentials, session=session) if i.id == ids[0]), None)
        if not inbound or (inbound.protocol in ("vless", "vmess") and not record.get("uuid")):
            raise PanelError("rename_identity")
        if _client_record(credentials, new, session) or _traffic(credentials, new, session) is not None:
            raise PanelError("rename_conflict")
        payload = _body(record, new)
        before = _template(credentials, session)
        bridge, final, tag = plan_routes(before, old, new, inbound.tag)
        stats = _traffic(credentials, old, session)
        if not stats:
            raise PanelError("rename_stats")
        _backup(directory, before, snapshot={"client": record, "inboundIds": ids, "traffic": stats})
        if _template(credentials, session) != before:
            raise PanelError("config_changed")
        try:
            _save_template(credentials, bridge, session)
        except PanelError:
            raise PanelError("rename_review") from None
        try:
            if _template(credentials, session) != bridge:
                raise PanelError("config_changed")
            for name in (old, new):
                _verify_user_route(credentials, name, inbound.tag, tag, session)
            if (_client_details(credentials, old, session) != (record, ids)
                    or _client_record(credentials, new, session)
                    or _traffic(credentials, new, session) is not None
                    or _template(credentials, session) != bridge):
                raise PanelError("config_changed")
        except (PanelError, ReadError):
            if _rollback(credentials, before, bridge, session):
                raise PanelError("rename_reverted") from None
            raise PanelError("rename_review") from None

        # If a write times out its outcome is unknown. Read back both names
        # before deciding whether any further configuration change is safe.
        try:
            response = _get_json(credentials, "clients/update/" + quote(old, safe=""), method="POST",
                                 json_body=payload, session=session)
        except PanelError:
            response = None
        try:
            if _client_record(credentials, old, session) is not None:
                if (isinstance(response, dict) and response.get("success") is False
                        and _client_details(credentials, old, session) == (record, ids)
                        and not _client_record(credentials, new, session)
                        and _rollback(credentials, before, bridge, session)):
                    raise PanelError("rename_reverted")
                raise PanelError("rename_review")
            current, attached = _client_details(credentials, new, session)
            if (attached != ids or current.get("id") != record["id"]
                    or _body(current, current.get("email")) != payload):
                raise PanelError("rename_review")
            latest = _traffic(credentials, new, session)
            if (not latest or latest["id"] != stats["id"]
                    or any(latest[k] < stats[k] for k in ("up", "down"))):
                raise PanelError("rename_traffic_review")
            if _template(credentials, session) != bridge:
                raise PanelError("rename_review")
            _save_template(credentials, final, session)
            if _template(credentials, session) != final:
                raise PanelError("rename_review")
            _verify_user_route(credentials, new, inbound.tag, tag, session)
        except (PanelError, ReadError) as error:
            if str(error) in {"rename_reverted", "rename_traffic_review"}:
                raise
            raise PanelError("rename_review") from None
        return True
