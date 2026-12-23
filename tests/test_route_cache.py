from types import SimpleNamespace

from test_panel_geo import scenario
from proxy_manager.monitoring.ssh_client import Endpoint, HostIdentity
from proxy_manager.provider.panel_client import PanelClient, PanelCredentials, PanelRows
from proxy_manager.services.panel_proxy_links import unique_proxy_links, match_proxy_rows
from proxy_manager.services.panel_geo import Finding, Result
from proxy_manager.services.route_cache import RouteCache


def cache(tmp_path, events, pin="fixture", force=False):
    return RouteCache(tmp_path, PanelCredentials("https://example.test", "fixture-token"),
                      HostIdentity(Endpoint("192.0.2.1"), "ssh-ed25519", pin), events.append, force=force)


def test_restart_cache_and_incremental_checks(tmp_path, scenario):
    run, options, requests = scenario
    events = []
    result = run(cache(tmp_path, events))
    assert events[0].rows[1].source == "config"
    assert result.rows[1].source == "verified"
    assert requests.count(("POST", "xray/routeTest")) == 46
    store = cache(tmp_path, events)
    assert b"8.8.4.1" not in store.path.read_bytes()
    store.preview([PanelClient(options.users[0], record_id=1)])
    assert events[-1].rows[1].source == "cache"
    assert not store.lookup(1, "another-user")
    assert not cache(tmp_path, events, "other").records
    requests.clear()
    result = run(store)
    assert result.rows[1].source == "cache"
    assert requests.count(("POST", "xray/routeTest")) == 2  # default route only
    requests.clear()
    options.snapshot["rules"][2]["ruleTag"] = "changed"
    result = run(cache(tmp_path, events))
    assert result.rows[1].source == "verified" and result.rows[2].source == "cache"
    assert requests.count(("POST", "xray/routeTest")) == 4
    requests.clear()
    run(cache(tmp_path, events, force=True))
    assert requests.count(("POST", "xray/routeTest")) == 46


def test_new_client_only_rechecks_affected_rules(tmp_path, scenario):
    run, options, requests = scenario
    run(cache(tmp_path, []))
    options.users.append("another-client")
    options.snapshot["rules"].append({"user": ["another-client"], "outboundTag": "proxy-24"})
    for key in ("disk", "runtime"):
        options.snapshot[key].append(["proxy-24", "socks", [["8.8.4.24", 1080]], False])
    requests.clear()
    result = run(cache(tmp_path, []))
    assert result.rows[24].status == "conflict"  # mock live engine disagrees
    assert requests.count(("POST", "xray/routeTest")) == 4


def test_timeout_keeps_config_tag_and_retries(tmp_path, scenario):
    run, options, requests = scenario
    options.slow = 3
    result = run(cache(tmp_path, []))
    row = result.rows[3]
    assert row.source == "config" and row.status == "route_timeout"
    data = PanelRows((PanelClient(result.users[3], record_id=3),), 1)
    links = unique_proxy_links(data, result, lambda _: ("1 KB", ""), lambda _: 1024)
    assert links[row.ip].usage == "—" and links[row.ip].tag == "test-user"
    requests.clear()
    options.slow = None
    assert run(cache(tmp_path, [])).rows[3].source == "verified"
    assert requests.count(("POST", "xray/routeTest")) == 4


def test_cache_expiry_and_conflict(tmp_path, scenario, monkeypatch):
    run, options, requests = scenario
    monkeypatch.setattr("proxy_manager.services.route_cache.time", lambda: 100)
    run(cache(tmp_path, []))
    store = cache(tmp_path, [])
    monkeypatch.setattr("proxy_manager.services.route_cache.time", lambda: 86501)
    assert not store.lookup(1, options.users[0])
    options.changed = True
    assert run(store).status == "changed" and not cache(tmp_path, []).records
    store.path.write_bytes(b"bad cache")
    assert not cache(tmp_path, []).records


def test_port_protocol_and_ambiguity():
    ip = "8.8.4.4"
    users = {1: "ISP-2", 2: "ISP-3"}
    data = PanelRows(tuple(PanelClient(name, record_id=i) for i, name in users.items()), 2)
    result = Result("ok", {i: Finding("located", ip, protocol="socks", port=9000+i) for i in users}, users)
    links = unique_proxy_links(data, result, lambda _: ("1 KB", ""), lambda _: 1024)
    rows = [SimpleNamespace(address=ip, port_socks=9000+i, port_http=None) for i in users]
    resolved = match_proxy_rows(rows, links)
    assert [resolved[id(row)].tag for row in rows] == ["ISP-2", "ISP-3"]
    rows[1].port_socks = 9001
    assert not match_proxy_rows(rows, links)
    rows[1].port_socks = None
    rows[1].port_http = 9001
    assert len(match_proxy_rows(rows, links)) == 1


def test_preview_updates_isp_before_checks_finish(tmp_path, qtbot, monkeypatch):
    from threading import Event
    from proxy_manager.services.geoip import Location
    from proxy_manager.services.proxy_query import ProxyQuery
    from proxy_manager.ui import panel_inventory as ui
    from proxy_manager.ui.pages.proxies import ProxiesPage
    from proxy_manager.ui.proxy_table_model import TAG_COLUMN, USAGE_COLUMN

    endpoint = Endpoint("192.0.2.1")
    pin = HostIdentity(endpoint, "ssh-ed25519", "fixture")
    profile = SimpleNamespace(endpoint=endpoint)
    geo = SimpleNamespace(lookup=lambda _: Location("ok", city="纽约市"))
    panel = ui.PanelInventory(geo=geo, provisioning=(tmp_path, tuple), ssh_context=lambda: (profile, pin))
    qtbot.addWidget(panel)
    row = SimpleNamespace(address="8.8.4.4", region="", country="", tag="manual", status="active",
                          profile_id="p", provider_id="fixture", order_id=None, username=None,
                          port_http=None, port_socks=9001, expires_on=None)
    repo = SimpleNamespace(list_proxies=lambda p: [row] if p == "p" else [], save_annotation=lambda *_: None)
    isp = ProxiesPage(ProxyQuery(repo))
    qtbot.addWidget(isp)
    panel.proxy_links_changed.connect(isp.update_panel_links)
    isp.reload("p")
    panel.credentials = PanelCredentials("https://example.test", "fixture-token")
    name = "ISP-42"
    client = PanelClient(name, up=1024, down=128, record_id=1)
    panel.display(PanelRows((client,), 1), 1)
    finish = Event()

    def inspect(*args, cache):
        cache.publish(Result("ok", {1: Finding("located", row.address, source="config")}, {1: name}))
        finish.wait(4)
        return Result("ok", {1: Finding("located", row.address)}, {1: name})

    monkeypatch.setattr(ui, "inspect_panel", inspect)
    panel.startup_geo = True
    panel.geo_tick()
    try:
        qtbot.waitUntil(lambda: isp.model.index(0, TAG_COLUMN).data() == name)
        assert "配置" in panel.table.item(0, ui.CITY_COLUMN).text()
        assert isp.model.index(0, USAGE_COLUMN).data() == "—"
        isp.reload("p")
        isp.search.setText(name)
        assert isp.model.rowCount() == 1 and row.tag == "manual"
    finally:
        finish.set()
        panel.geo_worker.join(timeout=3)
    panel.geo_tick()
    assert isp.model.index(0, USAGE_COLUMN).data() == "1.12 KB"
    assert panel.table.item(0, ui.CITY_COLUMN).text() == "纽约市"


def renamed_roster(options):
    from copy import deepcopy

    options.matched_count = 37
    options.users[:] = [f"fixture-{i}" for i in range(1, 39)]
    snapshot = options.snapshot
    snapshot["disk"] = snapshot["disk"][:2]
    snapshot["rules"] = snapshot["rules"][:2]
    for i, name in enumerate(options.users[:-1], 1):
        tag = f"proxy-{i}"
        snapshot["disk"].append([tag, "socks", [[f"8.8.4.{i}", 1080]], False])
        snapshot["rules"].append({"type": "field", "user": [name], "outboundTag": tag})
    snapshot["runtime"] = deepcopy(snapshot["disk"])
    options.template = {"routing": {"rules": deepcopy(snapshot["rules"])}, "outbounds": [
        {"tag": tag, "protocol": protocol, "settings": {"servers": [
            {"address": ip, "port": port, "users": [{"pass": "fixture-private"}]} for ip, port in servers]}}
        for tag, protocol, servers, _ in snapshot["disk"]]}
    for i, rule in enumerate(snapshot["rules"][2:34]):
        rule["user"][0] += "-26.12.31"
        options.template["routing"]["rules"][i+2]["enabled"] = True


def test_panel_rules_supersede_32_stale_disk_names(tmp_path, scenario):
    from proxy_manager.security.dpapi import unprotect_password

    run, options, requests = scenario
    renamed_roster(options)
    events = []
    result = run(cache(tmp_path, events))
    assert sum(bool(r.ip) for r in events[0].rows.values()) == 37
    assert sum(bool(r.ip) for r in result.rows.values()) == 37
    assert not any(r.live_only for r in result.rows.values())
    assert requests.count(("POST", "xray/routeTest")) == 76
    assert requests.count(("POST", "xray/")) == 2
    assert not any("update" in r for r in requests)
    store = cache(tmp_path, [])
    assert "fixture-private" not in unprotect_password(store.path.read_bytes())
    requests.clear()
    second = run(store)
    assert sum(r.source == "cache" for r in second.rows.values()) == 37
    assert requests.count(("POST", "xray/routeTest")) == 2


def test_conflicting_outbound_drops_cache_and_label(tmp_path, scenario):
    run, options, requests = scenario
    renamed_roster(options)
    run(cache(tmp_path, []))
    options.template["outbounds"][2]["settings"]["servers"][0]["port"] = 9090
    result = run(cache(tmp_path, []))
    assert result.rows[1].status == "conflict" and not result.rows[1].ip
    assert result.rows[2].source == "cache"
    assert not cache(tmp_path, []).lookup(1, options.users[0])


def test_disabled_rule_ignored_and_midcheck_change_invalidates(tmp_path, scenario):
    run, options, requests = scenario
    renamed_roster(options)
    options.template["routing"]["rules"].insert(0, {
        "user": [options.users[0]], "enabled": False, "outboundTag": "blocked"})
    assert run(cache(tmp_path, [])).rows[1].ip == "8.8.4.1"
    requests.clear()
    options.panel_change = True
    assert run(cache(tmp_path, [])).status == "changed"
    assert not cache(tmp_path, []).records


def test_slow_renamed_user_has_provisional_tag_without_usage(tmp_path, scenario):
    run, options, requests = scenario
    renamed_roster(options)
    options.slow = 7
    result = run(cache(tmp_path, []))
    client = PanelClient(options.users[6], record_id=7)
    links = unique_proxy_links(PanelRows((client,), 1), result, lambda _: ("10 KB", ""), lambda _: 10240)
    assert links["8.8.4.7"].tag == "fixture-7"
    assert links["8.8.4.7"].usage == "—"
    requests.clear()
    options.slow = None
    assert run(cache(tmp_path, [])).rows[7].source == "verified"
    assert requests.count(("POST", "xray/routeTest")) == 4
