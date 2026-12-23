from collections import Counter
from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest

from proxy_manager.monitoring.ssh_client import SshError
from proxy_manager.monitoring.xray_snapshot import SNAPSHOT_SCRIPT
from proxy_manager.provider.panel_client import PanelCredentials
from proxy_manager.services.panel_geo import (
    Finding, Outbound, ReadError, classify, inspect_panel, ordinary_route, panel_read,
)


@pytest.fixture
def scenario():
    users = [f"test-user-{n:02}" for n in range(23)]
    snapshot = {
        "stage": "ok", "process": [100, 1], "started_from_file": True, "script": False,
        "disk": [["direct", "freedom", [], False], ["blocked", "blackhole", [], False]],
        "rules": [{"ip": ["geoip:private"], "outboundTag": "blocked"},
                  {"protocol": ["bittorrent"], "outboundTag": "blocked"}],
    }
    for n, name in enumerate(users[:-1], 1):
        snapshot["disk"].append([f"proxy-{n}", "socks", [[f"8.8.4.{n}", 1080]], False])
        snapshot["rules"].append({"user": [name], "outboundTag": f"proxy-{n}"})
    snapshot["runtime"] = sorted(snapshot["disk"])
    options = SimpleNamespace(error=None, changed=False, route_failure=False, live_new=False, live_flaps=False)
    observed = []
    new_votes = 0

    def handler(req):
        nonlocal new_votes
        path = req.url.path.split("/panel/api/")[1]
        observed.append((req.method, path))
        if path == "xray/":
            assert req.method == "POST" and not req.content
            config = deepcopy(getattr(options, "template", None))
            if config is None:
                config = {"routing": {"rules": snapshot["rules"]}, "outbounds": [
                    {"tag": tag, "protocol": protocol, "settings": {"servers": [
                        {"address": address, "port": port} for address, port in servers]}}
                    for tag, protocol, servers, _ in snapshot["disk"]]}
            if getattr(options, "panel_change", False) and observed.count(("POST", "xray/")) > 1:
                config["routing"]["rules"] = []
            obj = {"xraySetting": json.dumps(config)}
        elif path == "clients/list":
            obj = [{"id": n, "email": u, "inboundIds": [7]} for n, u in enumerate(users, 1)]
        elif path == "inbounds/list/slim":
            obj = [{"id": 7, "tag": "test-in", "enable": True, "settings": {
                "clients": [{"email": name, "enable": True} for name in users]}}]
        elif path == "xray/routeTest":
            if options.route_failure:
                return httpx.Response(503)
            form = parse_qs(req.content.decode())
            assert form["ip"][0] in {"8.8.8.8", "1.1.1.1"} and "domain" not in form
            assert form["inboundTag"] == ["test-in"]
            n = users.index(form["email"][0]) + 1
            if n == getattr(options, "slow", None):
                raise httpx.ReadTimeout("fixture")
            if n == 23:
                new_votes += 1
            matched = n <= getattr(options, "matched_count", 22) or options.live_new and (not options.live_flaps or new_votes <= 2)
            obj = {"matched": matched, "outboundTag": f"proxy-{n}" if matched else ""}
        else:
            pytest.fail("unexpected RPC method")
        return httpx.Response(200, json={"success": True, "obj": obj})

    class Pinned:
        count = 0
        def __init__(self, endpoint):
            self.endpoint = endpoint
        def connect(self, pin, auth):
            assert pin == "approved" and auth == "local-fixture"
            if options.error:
                raise SshError(options.error)
        def read_xray_snapshot(self):
            self.count += 1
            result = deepcopy(snapshot)
            if options.live_new:
                result["runtime"].append(["proxy-23", "socks", [["8.8.4.23", 1080]], False])
            if options.changed and self.count == 2:
                result["process"][1] += 1
            return json.dumps(result)
        def close(self):
            observed.append("closed")

    options.users = users
    options.snapshot = snapshot

    def run(cache=None):
        return inspect_panel(PanelCredentials("https://example.test", "fixture-token"),
                             SimpleNamespace(endpoint="local-fixture"), "approved", Event(),
                             cache=cache, ssh_factory=Pinned, read_auth=lambda _: "local-fixture", transport=httpx.MockTransport(handler))
    return run, options, observed


def test_23_client_mapping_and_default(scenario):
    run, _, observed = scenario
    result = run()
    assert result.status == "ok"
    assert Counter(v.status for v in result.rows.values()) == {"located": 22, "default_direct": 1}
    assert len({v.ip for v in result.rows.values() if v.ip}) == 22
    assert all(v.conditional for v in result.rows.values())
    assert result.rows[23] == Finding("default_direct", conditional=True)
    assert observed.count(("POST", "xray/routeTest")) == 46
    assert observed[-1] == "closed"


def test_new_client_route_can_exist_only_in_running_core(scenario):
    run, options, observed = scenario
    options.live_new = True
    result = run()
    assert result.status == "ok"
    assert result.rows[23] == Finding("located", "8.8.4.23", True, "proxy-23", live_only=True)
    assert observed.count(("POST", "xray/routeTest")) == 48


def test_changing_live_route_does_not_generate_a_proxy_match(scenario):
    run, options, _ = scenario
    options.live_new = options.live_flaps = True
    result = run()
    assert result.status == "ok" and result.rows[23] == Finding("ambiguous", conditional=True)
    assert result.rows[22].status == "located"


@pytest.mark.parametrize("error", ["ssh_host_key_changed", "ssh_disconnected"])
def test_pinned_failure_does_not_call_panel(scenario, error):
    run, options, observed = scenario
    options.error = error
    result = run()
    assert result.status == "unavailable" and result.diagnostic == error and not result.rows
    assert observed == ["closed"]


def test_rpc_failure_and_runtime_change_do_not_return_old_rows(scenario):
    run, options, _ = scenario
    assert run().rows
    options.route_failure = True
    assert run().status == "unavailable" and not run().rows
    options.route_failure = False
    options.changed = True
    changed = run()
    assert changed.status == "changed" and not changed.rows


def test_order_and_conditional_selectors():
    u = {"user": ["a"], "outboundTag": "ordinary"}
    d = {"domain": ["domain:example.test"], "outboundTag": "other"}
    b = {"ip": ["geoip:private"], "outboundTag": "blocked"}
    assert ordinary_route([b, u, d], "a", "in") == ("ordinary", True)
    assert ordinary_route([d, u], "a", "in") == ("ambiguous", True)
    assert ordinary_route([u, d], "a", "in") == ("ordinary", False)
    assert ordinary_route([{"user": ["a"], "balancerTag": "bal"}], "a", "in") == ("ambiguous", True)


@pytest.mark.parametrize(("protocol", "servers", "chain", "status"), [
    ("freedom", (), False, "direct"), ("blackhole", (), False, "blocked"),
    ("socks", (("sample.example", 1080),), False, "domain"),
    ("http", (("[2001:4860::8888]", 8080),), False, "located"),
    ("socks", (("127.0.0.1", 1080),), False, "nonpublic"),
    ("socks", (("8.8.8.8", 1080),), True, "ambiguous"),
    ("socks", (("8.8.8.8", 1080), ("1.1.1.1", 1080)), False, "ambiguous"),
])
def test_classification(protocol, servers, chain, status):
    assert classify(Outbound(protocol, servers, chain)).status == status


@pytest.mark.parametrize("path", ["server/getConfigJson", "xray/", "xray/update", "xray/testOutbound",
                                "xray/AddOutbound", "xray/RemoveOutbound", "xray/AlterOutbound"])
def test_rpc_white_list_rejects_before_access(path):
    with pytest.raises(ReadError, match="panel_method_not_allowed"):
        panel_read(None, path)
    assert 'subprocess.run([exe,"api","lso",' in SNAPSHOT_SCRIPT
    assert not any(method in SNAPSHOT_SCRIPT for method in ("AddOutbound", "RemoveOutbound", "AlterOutbound"))


def test_route_rejects_arbitrary_context():
    with pytest.raises(ReadError, match="route_context_not_allowed"):
        panel_read(None, "xray/routeTest", data={"domain": "example.test"})


def test_partial_timeout_keeps_other_confirmed_rows(scenario):
    run, options, _ = scenario
    options.slow = 3
    result = run()
    assert result.status == "ok" and result.rows[3].status == "route_timeout"
    assert sum(row.status == "located" for row in result.rows.values()) == 21
    options.changed = True
    assert run().status == "changed"


def test_bounded_route_concurrency_and_cleanup():
    from threading import Barrier, Lock, enumerate as threads
    from time import monotonic
    from proxy_manager.services.panel_geo import _route_votes, inspection_budget

    barrier, lock = Barrier(4), Lock()
    active = peak = total = 0

    def read(path, *, data):
        nonlocal active, peak, total
        with lock:
            total += 1
            first = total <= 4
            active += 1
            peak = max(peak, active)
        if first:
            barrier.wait(timeout=4)
        with lock:
            active -= 1
        return {"matched": True, "outboundTag": data["email"]}

    requests = {i: (f"user-{i}", "entry") for i in range(50)}
    assert 65 < inspection_budget(50) < inspection_budget(200) <= 300
    votes = _route_votes(read, requests, monotonic() + inspection_budget(50))
    assert votes == {i: {f"user-{i}"} for i in requests}
    assert peak == 4 and total == 100 and active == 0
    assert not any(t.name.startswith("panel-route") for t in threads())
    assert set(_route_votes(read, requests, monotonic() - 1).values()) == {"budget"}
    assert total == 100


@pytest.mark.parametrize("reason", ["auth", "rate", "cancelled", "deadline"])
def test_fatal_probe_errors_stop_queued_tasks(reason):
    from time import monotonic
    from proxy_manager.services.panel_geo import _route_votes
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise ReadError(reason)

    with pytest.raises(ReadError, match=reason):
        _route_votes(fail, {i: (str(i), "in") for i in range(50)}, monotonic() + 10)
    assert 1 <= len(calls) <= 4
