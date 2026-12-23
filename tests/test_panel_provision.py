from copy import deepcopy
from dataclasses import replace
import json
from urllib.parse import parse_qs, quote

import httpx
import pytest

from proxy_manager.provider.panel_client import PanelCredentials, PanelError
from proxy_manager.provider.panel_provision import XTLS_VISION, ClientDraft, Inbound, ProxyEndpoint, provision_client
from proxy_manager.security.dpapi import unprotect_password


CREDENTIALS = PanelCredentials("https://fixture.test/panel", "fixture-token")
DRAFT = ClientDraft("ISP-24-27.01.08", Inbound(2, "entry", "Fixture", "vless", tls_flow_capable=True),
                    ProxyEndpoint("socks", "192.0.2.33", 1080, "fixture-user", "fixture-password"),
                    "A", "New York", 8)
BASE = {
    "outbounds": [{"tag": "direct", "protocol": "freedom"}, {"tag": "block", "protocol": "blackhole"}],
    "routing": {"rules": [
        {"type": "field", "protocol": ["bittorrent"], "outboundTag": "block"},
        {"type": "field", "network": "tcp,udp", "outboundTag": "direct"},
    ]},
}
TEST_URL = "https://example.test/generate_204"


class PanelFixture:
    def __init__(self):
        self.config = deepcopy(BASE)
        self.writes = []
        self.record = None
        self.route_override = None
        self.client_result = "success"
        self.template_reads = 0
        self.concurrent_edit_on_read = None
        self.save_times_out = False
        self.panel_version = "3.7.0"
        self.template_wrapped = False

    def __call__(self, request):
        assert request.url.host == "fixture.test"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        route = request.url.path.split("/panel/api/", 1)[1]
        if route == "server/status":
            assert request.method == "GET"
            return self.ok({"panelVersion": self.panel_version})
        if route == "inbounds/options":
            assert request.method == "GET"
            return self.ok([{"id": 2, "tag": "entry", "remark": "Fixture", "protocol": "vless",
                             "tlsFlowCapable": True, "enable": True}])
        if route == "clients/list":
            assert request.method == "GET"
            return self.ok([{key: value for key, value in self.record.items() if key != "inboundIds"}]
                           if self.record is not None else [])
        if route.startswith("clients/get/"):
            assert request.method == "GET" and self.record is not None
            assert request.url.raw_path.endswith(("/" + quote(self.record["email"], safe="")).encode())
            client = {key: value for key, value in self.record.items() if key != "inboundIds"}
            return self.ok({"client": client, "inboundIds": self.record["inboundIds"]})
        if route == "xray/":
            assert request.method == "POST"
            self.template_reads += 1
            if self.template_reads == self.concurrent_edit_on_read:
                self.config["log"] = {"loglevel": "warning"}
            obj = {"xraySetting": self.config, "outboundTestUrl": TEST_URL,
                   "inboundTags": ["entry"], "clientReverseTags": []}
            return self.ok(json.dumps(obj) if self.template_wrapped else obj)
        if route == "xray/routeTest":
            assert request.method == "POST"
            payload = parse_qs(request.content.decode())
            assert payload["email"] == self.config["routing"]["rules"][1]["user"]
            assert payload["inboundTag"] == ["entry"]
            assert payload["ip"] in (["8.8.8.8"], ["1.1.1.1"])
            return self.ok({"outboundTag": self.route_override or self.config["outbounds"][-1]["tag"]})
        if route == "xray/update":
            assert request.method == "POST"
            self.writes.append(route)
            payload = parse_qs(request.content.decode())
            assert payload["outboundTestUrl"] == [TEST_URL]
            if self.save_times_out:
                raise httpx.ReadTimeout("simulated delay")
            self.config = json.loads(payload["xraySetting"][0])
            return self.ok(None)
        assert route == "clients/add" and request.method == "POST"
        self.writes.append(route)
        payload = json.loads(request.content)
        assert self.config["routing"]["rules"][1]["user"] == [payload["client"]["email"]]
        if self.client_result == "timeout":
            raise httpx.ReadTimeout("simulated delay")
        if self.client_result == "reject":
            return httpx.Response(200, json={"success": False, "msg": "fixture-password"})
        self.record = {**payload["client"], "inboundIds": payload["inboundIds"]}
        return self.ok(None)

    @staticmethod
    def ok(obj):
        return httpx.Response(200, json={"success": True, "obj": obj})

    def provision(self, path, draft=DRAFT):
        return provision_client(CREDENTIALS, draft, path, transport=httpx.MockTransport(self))


def test_creates_client_only_after_runtime_route_verification_and_encrypts_backup(tmp_path):
    panel = PanelFixture()
    created = panel.provision(tmp_path)
    assert panel.writes == ["xray/update", "clients/add"]
    proxy = panel.config["outbounds"][-1]
    assert proxy["settings"]["servers"] == [
        {"address": "192.0.2.33", "port": 1080, "users": [{"user": "fixture-user", "pass": "fixture-password"}]},
    ]
    rules = panel.config["routing"]["rules"]
    assert rules[0] == BASE["routing"]["rules"][0]
    assert rules[2] == BASE["routing"]["rules"][1]
    assert rules[1] == {"type": "field", "user": [DRAFT.name], "inboundTag": ["entry"], "outboundTag": proxy["tag"]}
    assert panel.record["subId"] == created.sub_id
    assert panel.record["trafficReset"] == "monthly" and panel.record["trafficResetDay"] == 8
    backup, = (tmp_path / "panel-config-backups").glob("*.dpapi")
    assert json.loads(unprotect_password(backup.read_bytes())) == {"xraySetting": BASE, "outboundTestUrl": TEST_URL}


@pytest.mark.parametrize(("setup", "reason", "writes"), [
    ({"route_override": "direct"}, "route_rolled_back", ["xray/update", "xray/update"]),
    ({"client_result": "reject"}, "client_rolled_back", ["xray/update", "clients/add", "xray/update"]),
    ({"client_result": "timeout"}, "review_required", ["xray/update", "clients/add"]),
    ({"concurrent_edit_on_read": 2}, "config_changed", []),
    ({"route_override": "direct", "concurrent_edit_on_read": 4}, "review_required", ["xray/update"]),
    ({"record": {"email": DRAFT.name}}, "conflict", []),
    ({"panel_version": "3.6.0"}, "panel_version", []),
    ({"save_times_out": True}, "review_required", ["xray/update"]),
])
def test_aborts_conflicts_and_only_compensates_confirmed_owned_changes(tmp_path, setup, reason, writes):
    panel = PanelFixture()
    for key, value in setup.items():
        setattr(panel, key, value)
    with pytest.raises(PanelError, match=f"^{reason}$"):
        panel.provision(tmp_path)
    assert panel.writes == writes
    if reason.endswith("_rolled_back"):
        assert panel.config == BASE
    if setup.get("concurrent_edit_on_read"):
        assert panel.config["log"] == {"loglevel": "warning"}


def test_failed_backup_and_missing_port_prevent_all_writes(tmp_path):
    panel = PanelFixture()
    (tmp_path / "panel-config-backups").touch()
    with pytest.raises(PanelError, match="^backup$"):
        panel.provision(tmp_path)
    invalid = replace(DRAFT, endpoint=replace(DRAFT.endpoint, port=None))
    with pytest.raises(PanelError, match="^proxy_input$"):
        panel.provision(tmp_path, invalid)
    assert not panel.writes


def test_gui_cancel_is_read_only_and_create_refreshes_inventory(qtbot, tmp_path, monkeypatch):
    from proxy_manager.ui import panel_inventory
    from proxy_manager.provider.panel_provision import ProvisionedClient

    inventory = panel_inventory.PanelInventory(provisioning=(tmp_path, tuple))
    qtbot.addWidget(inventory)
    inventory.credentials = CREDENTIALS
    writes, reloads = [], []
    monkeypatch.setattr(panel_inventory, "fetch_inbounds", lambda _: (DRAFT.inbound,))
    monkeypatch.setattr(panel_inventory, "provision_client",
                        lambda *args: (writes.append(args), ProvisionedClient("fixture-sub"))[1])
    monkeypatch.setattr(inventory, "refresh_clients", lambda: reloads.append(True))
    inventory.update_buttons()
    inventory.add_client.click()
    qtbot.waitUntil(lambda: inventory.create_dialog is not None)
    inventory.create_dialog.reject()
    assert not writes
    inventory.add_client.click()
    qtbot.waitUntil(lambda: inventory.create_dialog is not None)
    form = inventory.create_dialog
    form.name.setText(DRAFT.name)
    form.host.setText(DRAFT.endpoint.address)
    form.submit.click()
    qtbot.waitUntil(lambda: bool(reloads))
    assert len(writes) == 1 and writes[0][1].name == DRAFT.name
    assert "已添加" in inventory.create_status.text()
    assert inventory.shutdown()


def test_proxy_source_autofills_selected_protocol_and_restores_manual_entry(qtbot):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QLineEdit

    from proxy_manager.security.dpapi import protect_password
    from proxy_manager.ui.panel_add_client import AddPanelClientDialog

    saved = SimpleNamespace(tag="ISP-4", address="192.0.2.4", port_socks=1088, port_http=8088,
                            username="test-user", password_encrypted=protect_password("test-password"))
    socks_only = SimpleNamespace(tag="ISP-14", address="192.0.2.14", port_socks=1089, port_http=None,
                                 username="", password_encrypted=None)
    form = AddPanelClientDialog(None, (DRAFT.inbound,), (socks_only, saved))
    qtbot.addWidget(form)
    form.show()
    assert [form.source.itemText(i) for i in range(form.source.count())] == [
        "手动输入", "Proxy-Seller", "Proxy-Cheap", "自定义代理",
    ]
    assert form.port.value() == 1080 and not form.saved_proxy.isVisible()
    form.host.setText("192.0.2.9")
    form.port.setValue(9090)
    form.source.setCurrentIndex(form.source.findData("proxyseller"))
    assert form.saved_proxy.isVisible() and not form.submit.isEnabled()
    assert form.saved_proxy.itemText(1).startswith("ISP-4")
    form.saved_proxy.setCurrentIndex(1)
    assert form.host.text() == saved.address and form.port.value() == saved.port_socks
    assert form.username.text() == saved.username and form.password.text() == "test-password"
    assert form.password.echoMode() == QLineEdit.EchoMode.Password
    assert form.host.isReadOnly() and form.port.isReadOnly()
    form.protocol.setCurrentIndex(form.protocol.findData("http"))
    assert form.port.value() == saved.port_http
    assert form.draft().endpoint.protocol == "http"
    form.saved_proxy.setCurrentIndex(2)
    assert not form.submit.isEnabled() and form.port.value() == 0
    assert not form.username.text() and not form.password.text()
    form.source.setCurrentIndex(form.source.findData("manual"))
    assert form.host.text() == "192.0.2.9" and form.port.value() == 9090
    assert not form.host.isReadOnly() and form.submit.isEnabled()
    form.clear_secrets()
    assert not form.password.text() and form.saved_endpoint is None


def test_failed_saved_password_clears_previous_proxy_and_prevents_submission(qtbot):
    from types import SimpleNamespace

    from proxy_manager.security.dpapi import protect_password
    from proxy_manager.ui.panel_add_client import AddPanelClientDialog

    good = SimpleNamespace(tag="ISP-1", address="192.0.2.1", port_socks=1080, port_http=None,
                           username="test-user", password_encrypted=protect_password("test-password"))
    bad = SimpleNamespace(tag="ISP-2", address="192.0.2.2", port_socks=1080, port_http=None,
                          username="test-user", password_encrypted=b"invalid")
    form = AddPanelClientDialog(None, (DRAFT.inbound,), (good, bad))
    qtbot.addWidget(form)
    form.source.setCurrentIndex(form.source.findData("proxyseller"))
    form.saved_proxy.setCurrentIndex(1)
    assert form.submit.isEnabled()
    form.saved_proxy.setCurrentIndex(2)
    assert not form.submit.isEnabled()
    assert not form.host.text() and not form.username.text() and not form.password.text()
    assert "无法解密" in form.proxy_help.text()

def test_transient_inbound_read_retries_but_write_timeout_never_repeats(tmp_path):
    from proxy_manager.provider.panel_provision import ProvisionError

    panel = PanelFixture()
    panel.save_times_out = True
    inbound_reads = 0

    def transport(request):
        nonlocal inbound_reads
        if request.url.path.endswith("/inbounds/options"):
            inbound_reads += 1
            if inbound_reads == 1:
                raise httpx.ReadTimeout("private upstream detail")
        return panel(request)

    with pytest.raises(ProvisionError, match="^review_required$") as error:
        provision_client(CREDENTIALS, DRAFT, tmp_path, transport=httpx.MockTransport(transport))
    assert error.value.stage == "save" and error.value.detail == "timeout"
    assert inbound_reads == 2
    assert panel.writes == ["xray/update"]


def test_closed_preflight_reports_failed_stage_without_writing_or_exposing_response(tmp_path):
    from proxy_manager.provider.panel_provision import ProvisionError
    from proxy_manager.ui.panel_inventory import provision_message

    panel = PanelFixture()
    inbound_reads = 0

    def transport(request):
        nonlocal inbound_reads
        if request.url.path.endswith("/inbounds/options"):
            inbound_reads += 1
            raise httpx.ReadTimeout("private upstream detail")
        return panel(request)

    with pytest.raises(ProvisionError, match="^timeout$") as error:
        provision_client(CREDENTIALS, DRAFT, tmp_path, transport=httpx.MockTransport(transport))
    message = provision_message(error.value)
    assert "复核入站" in message and "超时" in message and "尚未提交" in message
    assert "private upstream detail" not in message
    assert inbound_reads == 2 and not panel.writes
    assert not (tmp_path / "panel-config-backups").exists()

def test_panel_can_load_documented_json_string_template_over_gzip(tmp_path):
    import gzip
    from proxy_manager.provider.panel_provision import DEFAULT_OUTBOUND_TEST_URL

    panel = PanelFixture()

    def transport(request):
        if request.url.path.endswith("/xray/"):
            payload = {"success": True, "obj": {"xraySetting": json.dumps(panel.config)}}
            gzipped = gzip.compress(json.dumps(payload).encode())
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(gzipped))
        if request.url.path.endswith("/xray/update"):
            form = parse_qs(request.content.decode())
            assert form["outboundTestUrl"] == [DEFAULT_OUTBOUND_TEST_URL]
            panel.config = json.loads(form["xraySetting"][0])
            panel.writes.append("xray/update")
            return panel.ok(None)
        return panel(request)

    result = provision_client(CREDENTIALS, DRAFT, tmp_path, transport=httpx.MockTransport(transport))
    assert panel.writes == ["xray/update", "clients/add"]
    assert result.sub_id == panel.record["subId"]
    backup, = (tmp_path / "panel-config-backups").glob("*.dpapi")
    restored = json.loads(unprotect_password(backup.read_bytes()))
    assert restored == {"xraySetting": BASE, "outboundTestUrl": DEFAULT_OUTBOUND_TEST_URL}


@pytest.mark.parametrize(("payload", "reason"), [
    ({"success": False, "msg": "private error detail"}, "template_rejected"),
    ({"success": True, "obj": None}, "template_envelope"),
    ({"success": True, "obj": {"xraySetting": "private non-json value"}}, "template_json"),
    ({"success": True, "obj": {"xraySetting": BASE, "outboundTestUrl": 1}}, "template_test_url"),
])
def test_bad_template_shape_reports_specific_failure_before_backup_or_writes(tmp_path, payload, reason):
    from proxy_manager.provider.panel_provision import ProvisionError
    from proxy_manager.ui.panel_inventory import provision_message

    panel = PanelFixture()

    def transport(request):
        if request.url.path.endswith("/xray/"):
            return httpx.Response(200, json=payload)
        return panel(request)

    with pytest.raises(ProvisionError, match=f"^{reason}$") as error:
        provision_client(CREDENTIALS, DRAFT, tmp_path, transport=httpx.MockTransport(transport))
    assert error.value.stage == "template"
    assert "private" not in provision_message(error.value)
    assert not panel.writes and not (tmp_path / "panel-config-backups").exists()


def test_exact_production_response_shape_wraps_object_and_roster_does_not_include_attachments(tmp_path):
    panel = PanelFixture()
    panel.template_wrapped = True
    created = panel.provision(tmp_path, replace(DRAFT, name="New.Proxy+Test@node", flow=XTLS_VISION))
    assert panel.writes == ["xray/update", "clients/add"]
    assert panel.record["subId"] == created.sub_id
    assert panel.record["inboundIds"] == [DRAFT.inbound.id]
    assert panel.record["flow"] == XTLS_VISION


def test_client_detail_with_another_inbound_never_reports_success_or_retries_write(tmp_path):
    panel = PanelFixture()

    def transport(request):
        if request.url.path.endswith("/clients/get/" + DRAFT.name):
            assert panel.record is not None
            return panel.ok({"client": panel.record, "inboundIds": [DRAFT.inbound.id + 1]})
        return panel(request)

    with pytest.raises(PanelError, match="^review_required$") as error:
        provision_client(CREDENTIALS, DRAFT, tmp_path, transport=httpx.MockTransport(transport))
    assert error.value.stage == "receipt" and panel.writes == ["xray/update", "clients/add"]


def test_new_client_form_defaults_to_vision_only_for_compatible_vless(qtbot):
    from PySide6.QtWidgets import QLabel
    from proxy_manager.ui.panel_add_client import AddPanelClientDialog

    ordinary = Inbound(3, "ordinary", "Ordinary", "vless")
    trojan = Inbound(4, "trojan", "Trojan", "trojan", tls_flow_capable=True)
    form = AddPanelClientDialog(None, (DRAFT.inbound, ordinary, trojan), ())
    qtbot.addWidget(form)
    form.show()
    labels = {label.text() for label in form.findChildren(QLabel)}
    assert not {"分组", "备注"} & labels
    assert form.flow.isEnabled() and form.flow.currentData() == XTLS_VISION
    form.name.setText(DRAFT.name)
    form.host.setText(DRAFT.endpoint.address)
    draft = form.draft()
    assert draft.group == "" and draft.comment == ""
    assert draft.objects()[2]["flow"] == XTLS_VISION
    form.flow.setCurrentIndex(form.flow.findData(""))
    assert "flow" not in form.draft().objects()[2]
    form.inbound.setCurrentIndex(1)
    assert not form.flow.isEnabled() and form.flow.currentData() == ""
    with pytest.raises(PanelError, match="^client_input$"):
        replace(form.draft(), flow=XTLS_VISION).objects()
    form.inbound.setCurrentIndex(2)
    assert not form.flow.isVisible()
    form.inbound.setCurrentIndex(0)
    assert form.flow.isVisible() and form.flow.currentData() == XTLS_VISION
