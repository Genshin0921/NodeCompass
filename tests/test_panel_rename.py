import json
from urllib.parse import parse_qs

import httpx
import pytest
from test_panel_provision import CREDENTIALS, DRAFT, PanelFixture

from proxy_manager.provider.panel_client import PanelClient, PanelRows, PanelError
from proxy_manager.provider.panel_rename import rename_client
from proxy_manager.security.dpapi import unprotect_password
from proxy_manager.ui import panel_inventory

OLD = DRAFT.name
NEW = "ISP-24"
SELECTED = PanelClient(OLD, sub_id="stable", record_id=42)


class RenamePanel(PanelFixture):
    def __init__(self):
        super().__init__()
        outbound, rule, client = DRAFT.objects()
        self.config["outbounds"].append(outbound)
        self.config["routing"]["rules"].insert(1, rule)
        self.record = dict(client, uuid=client["id"], id=42, subId="stable", inboundIds=[2],
                           createdAt=456, updatedAt=590, limitHwid=2)
        self.submitted = None
        self.upload = 300
        self.mode = ""

    def __call__(self, request):
        route = request.url.path.split("/panel/api/")[1]
        if route.startswith("clients/traffic/"):
            assert request.method == "GET"
            email = route.split("/")[-1]
            return self.ok(dict(email=email, id=10, up=self.upload, down=700)
                           if email == self.record["email"] else None)
        if route == "xray/routeTest":
            assert parse_qs(request.content.decode())["email"][0] in self.config["routing"]["rules"][1]["user"]
            return self.ok({"outboundTag": self.route_override or self.config["outbounds"][-1]["tag"]})
        if route == "clients/update/" + OLD:
            assert request.method == "POST"
            self.writes.append(route)
            data = self.submitted = json.loads(request.content)
            assert data["id"] == self.record["uuid"] and data["subId"] == "stable"
            assert data["created_at"] == 456 and data["limitHwid"] == 2
            assert data["trafficResetDay"] == 8 and data["email"] == NEW
            assert self.config["routing"]["rules"][1]["user"] == [OLD, NEW]
            if self.mode == "reject":
                return httpx.Response(200, json={"success": False})
            self.record.update(email=NEW, updatedAt=666)
            self.upload += 1
            if self.mode == "timeout":
                raise httpx.ReadTimeout("fixture")
            if self.mode == "reset":
                self.upload = 0
            if self.mode == "changed":
                self.record["subId"] = "different"
            return self.ok(None)
        return super().__call__(request)

    def rename(self, directory, new=NEW):
        return rename_client(CREDENTIALS, SELECTED, new, directory, transport=httpx.MockTransport(self))


@pytest.mark.parametrize("mode", ["", "timeout"])
def test_in_place_rename(tmp_path, mode):
    panel = RenamePanel()
    panel.mode = mode
    assert panel.rename(tmp_path)
    assert panel.writes == ["xray/update", "clients/update/" + OLD, "xray/update"]
    rule = panel.config["routing"]["rules"][1]
    assert rule["user"] == [NEW] and rule["inboundTag"] == ["entry"]
    assert panel.config["outbounds"][-1]["tag"] == rule["outboundTag"] == "nc-" + NEW
    backup, = tmp_path.rglob("before-rename*.dpapi")
    assert b"fixture-password" not in backup.read_bytes()
    snapshot = json.loads(unprotect_password(backup.read_bytes()))["snapshot"]
    assert snapshot["client"]["email"] == OLD and snapshot["traffic"]["up"] == 300


@pytest.mark.parametrize("mode", ["reject", "reset", "changed", "route"])
def test_rename_failures(tmp_path, mode):
    panel = RenamePanel()
    panel.mode = mode
    if mode == "route":
        panel.route_override = "direct"
    with pytest.raises(PanelError):
        panel.rename(tmp_path)
    assert panel.writes.count("clients/update/" + OLD) <= 1
    if mode in {"reject", "route"}:
        assert panel.config["routing"]["rules"][1]["user"] == [OLD]
    else:
        assert panel.config["routing"]["rules"][1]["user"] == [OLD, NEW]


@pytest.mark.parametrize("case", ["duplicate", "shared", "race", "input", "identity", "backup"])
def test_rename_refuses_unsafe_writes(tmp_path, case):
    panel = RenamePanel()
    if case == "duplicate":
        panel.config["outbounds"].append({"tag": "nc-" + NEW})
    if case == "shared":
        panel.config["routing"]["rules"].append({"user": ["other"], "outboundTag": "nc-" + OLD})
    if case == "race":
        panel.concurrent_edit_on_read = 2
    if case == "identity":
        panel.record["subId"] = "other"
    if case == "backup":
        (tmp_path / "panel-config-backups").touch()
    with pytest.raises(PanelError):
        panel.rename(tmp_path, "../path" if case == "input" else NEW)
    assert not panel.writes


def test_rename_button(qtbot, monkeypatch, tmp_path):
    page = panel_inventory.PanelInventory(provisioning=(tmp_path, tuple))
    qtbot.addWidget(page)
    page.credentials = CREDENTIALS
    page.display(PanelRows((SELECTED,), 1), 1)
    page.table.selectRow(0)
    calls = []
    monkeypatch.setattr(panel_inventory, "rename_client", lambda *args: calls.append(args) or True)
    monkeypatch.setattr(page, "refresh_clients", lambda: None)
    page.rename_button.click()
    page.create_dialog.submit.click()
    assert not calls
    page.create_dialog.name.setText(NEW)
    page.create_dialog.submit.click()
    qtbot.waitUntil(lambda: page.job is None)
    assert calls == [(CREDENTIALS, SELECTED, NEW, tmp_path)]
    assert "已重命名" in page.create_status.text()


@pytest.mark.parametrize(("value", "expected"), [
    ("", None), (None, None), ([], None), (" , ", None),
    ("192.0.2.1/32", ["192.0.2.1/32"]),
    ("192.0.2.1/32, , 2001:db8::1/128", ["192.0.2.1/32", "2001:db8::1/128"]),
    (["192.0.2.1/32", "2001:db8::1/128"], ["192.0.2.1/32", "2001:db8::1/128"]),
])
def test_allowed_ips_update_format(tmp_path, value, expected):
    panel = RenamePanel()
    panel.record["allowedIPs"] = value
    assert panel.rename(tmp_path)
    if expected is None:
        assert "allowedIPs" not in panel.submitted
    else:
        assert panel.submitted["allowedIPs"] == expected
    assert panel.record["allowedIPs"] == value


@pytest.mark.parametrize("value", [42, {}, ["192.0.2.1/32", None]])
def test_invalid_allowed_ips_stops_before_route_write(tmp_path, value):
    panel = RenamePanel()
    panel.record["allowedIPs"] = value
    with pytest.raises(PanelError, match="rename_identity"):
        panel.rename(tmp_path)
    assert not panel.writes
