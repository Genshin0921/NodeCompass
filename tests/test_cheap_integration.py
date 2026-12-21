from dataclasses import replace
import json
from unittest.mock import Mock

import httpx
import pytest

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.panel_provision import Inbound
from proxy_manager.provider.proxy_cheap import CheapClient, ProxyCheapKeys, SERVICE, ORDER
from proxy_manager.security.credentials import StoredCredential
from proxy_manager.security.dpapi import protect_password, unprotect_password
from proxy_manager.services.cheap_checkout import CheapCheckout, CheapOrder
from proxy_manager.services.export import ExportService
from proxy_manager.services.sync import SyncService, SyncResult
from proxy_manager.storage.models import Proxy
from proxy_manager.storage.repositories import Repository
from proxy_manager.ui import cheap_purchase_dialog
from proxy_manager.ui.main_window import MainWindow
from proxy_manager.ui.panel_add_client import AddPanelClientDialog

KEYS = ProxyCheapKeys("test-key", "test-secret")
SELLER = StoredCredential("seller", "seller-fixture")
CONFIG = CheapOrder("standard", "US", ("months", 1), 1)
ROW = {"id": 42, "status": "ACTIVE", "networkType": "RESIDENTIAL_STATIC",
       "authentication": {"username": "fixture", "password": "dummy-password"},
       "connection": {"publicIp": "192.0.2.14", "connectIp": "192.0.2.15", "httpPort": 8000, "socks5Port": 1080},
       "countryCode": "US", "expiresAt": "2027-04-01T12:00:00Z"}


class Fixture:
    def __init__(self):
        self.plans = [{"id": "basic", "label": "Basic"}, {"id": "standard", "label": "Dedicated"}]
        self.countries = ["DE", "US"]
        self.rows = [ROW, {"networkType": "OTHER"}]
        self.calls = []
        self.total = 3.05
        self.balance = 15
        self.fail = None
        self.transport = httpx.MockTransport(self.respond)

    def respond(self, request):
        assert request.url.host == "api.proxy-cheap.com" and request.url.scheme == "https"
        assert request.headers["X-Api-Key"] == KEYS.key and request.headers["X-Api-Secret"] == KEYS.secret
        path = request.url.path
        payload = json.loads(request.content) if request.content else None
        self.calls.append((path, payload))
        assert request.method == ("POST" if path.startswith(ORDER) else "GET")
        if path == "/proxies":
            body = self.rows
        elif path == "/v2/order":
            body = {"services": [{"id": SERVICE, "plans": self.plans}]}
        elif path == ORDER:
            body = {"serviceId": SERVICE, "countries": self.countries, "periods": {"months": [1, 3]},
                    "regions": {"US": [{"id": "NY", "label": "New York", "isps": ["a"]}]},
                    "cities": {"US": [{"id": "NYC", "label": "New York City", "region": "NY", "isps": ["a"]}]},
                    "isps": {"US": [{"id": "a", "label": "Fixture A"}, {"id": "b", "label": "Fixture B"}]}}
        elif path == ORDER + "/price":
            body = {"currency": "USD", "priceNoDiscounts": 3.39, "discountAmount": 0.34,
                    "finalPrice": self.total, "appliedDiscounts": [{"id": "coupon"}]}
            if payload.get("couponCode") == "invalid":
                body = {"errors": {"couponCode": [{"code": "INVALID_COUPON_CODE"}]}}
        elif path == "/account/balance":
            body = {"balance": self.balance}
        else:
            assert path == ORDER + "/execute"
            if self.fail == "timeout":
                raise httpx.ReadTimeout("fixture")
            body = {"id": "sample-id", "totalPrice": 4 if self.fail else self.total}
        return httpx.Response(200, json=body)

    def checkout(self, path):
        return CheapCheckout(path, KEYS, transport=self.transport)


def test_cheap_dialog_and_purchase(qtbot, tmp_path, monkeypatch):
    api = Fixture()
    audit = Mock()
    dialog = cheap_purchase_dialog.CheapPurchaseDialog(None, api.checkout(tmp_path),
                                                       lambda job, done, msg: done(job()), audit)
    qtbot.addWidget(dialog)
    dialog.load()
    assert dialog.plan.currentText() == "专用版" and dialog.country.currentText() == "美国"
    assert api.calls[-1] == (ORDER, {"planId": "standard"})
    assert dialog.period.currentText() == "1个月"
    assert not dialog.renew.isChecked()
    dialog.region.setCurrentIndex(1)
    dialog.city.setCurrentIndex(1)
    assert dialog.isp.count() == 2
    dialog.isp.setCurrentIndex(1)
    dialog.coupon.setText("fixture")
    dialog.check.click()
    assert dialog.buy.isEnabled()
    dialog.quantity.setValue(2)
    assert not dialog.buy.isEnabled()
    dialog.check.click()
    monkeypatch.setattr(cheap_purchase_dialog, "_confirm", lambda *a: False)
    dialog.buy.click()
    assert not any(p.endswith("execute") for p, _ in api.calls)
    monkeypatch.setattr(cheap_purchase_dialog, "_confirm", lambda *a: True)
    dialog.buy.click()
    audit.assert_called_once_with("success")
    assert dialog.order_id == "sample-id"
    path, payload = api.calls[-1]
    assert path == ORDER + "/execute"
    assert payload == {**CONFIG.payload(), "region": "NY", "city": "NYC", "ispId": "a",
                       "quantity": 2, "couponCode": "fixture", "traffic": 1, "autoExtend": {"isEnabled": False}}
    assert not dialog.checkout.pending.exists()


def test_unavailable_defaults_require_explicit_selection(qtbot, tmp_path):
    api = Fixture()
    api.plans.pop()
    api.countries.remove("US")
    dialog = cheap_purchase_dialog.CheapPurchaseDialog(None, api.checkout(tmp_path),
                                                       lambda job, done, msg: done(job()), Mock())
    qtbot.addWidget(dialog)
    dialog.load()
    assert not dialog.plan.currentData() and not dialog.check.isEnabled()
    dialog.plan.setCurrentIndex(1)
    assert not dialog.country.currentData() and not dialog.check.isEnabled()
    dialog.country.setCurrentIndex(1)
    assert dialog.check.isEnabled()


@pytest.mark.parametrize("failure", ["timeout", "mismatch"])
def test_paid_uncertainty_never_retries(tmp_path, failure):
    api = Fixture()
    api.fail = failure
    checkout = api.checkout(tmp_path)
    quote = checkout.quote(CONFIG)
    with pytest.raises(ProviderError, match="order_unknown|receipt_mismatch"):
        checkout.checkout(CONFIG, quote)
    with pytest.raises(ProviderError, match="order_pending"):
        api.checkout(tmp_path).checkout(CONFIG, quote)
    assert sum(p.endswith("/execute") for p, _ in api.calls) == 1
    assert not (tmp_path / "isp-purchase-pending").exists()


def test_price_change_balance_coupon_and_input_guard(tmp_path):
    api = Fixture()
    checkout = api.checkout(tmp_path)
    with pytest.raises(ProviderError, match="coupon_rejected"):
        checkout.quote(replace(CONFIG, coupon="invalid"))
    quote = checkout.quote(CONFIG)
    with pytest.raises(ProviderError, match="quote_changed"):
        checkout.checkout(replace(CONFIG, renew=True), quote)
    api.balance = 0
    with pytest.raises(ProviderError, match="insufficient_balance"):
        checkout.checkout(CONFIG, quote)
    api.total = 4
    with pytest.raises(ProviderError, match="quote_changed"):
        checkout.checkout(CONFIG, quote)
    assert not checkout.pending.exists()
    assert not any(path.endswith("execute") for path, _ in api.calls)


def seed(database, monkeypatch):
    repo = Repository(database)
    row = Proxy(profile_id=SELLER.profile_id, provider_id="42", address="192.0.2.1",
                password_encrypted=protect_password("seller-pass"), port_http=81, port_socks=9090)
    with database.sessions.begin() as session:
        session.add(row)
    repo.save_annotation(repo.get_proxy(SELLER.profile_id, "42"), "tag", "ISP-4")
    api = Fixture()
    monkeypatch.setattr("proxy_manager.services.sync.CheapClient", lambda keys: CheapClient(keys, transport=api.transport))
    return repo, api


def test_sync_isolated_and_annotation_retained(database, monkeypatch, tmp_path):
    repo, api = seed(database, monkeypatch)
    sync = SyncService(database)
    previous = repo.get_proxy(SELLER.profile_id, "42").password_encrypted
    assert sync.run(KEYS).count == 1
    row = repo.get_proxy(KEYS.profile_id, "42")
    assert row.address == "192.0.2.15" and row.expires_on.isoformat() == "2027-04-01"
    assert unprotect_password(row.password_encrypted) == "dummy-password"
    repo.save_annotation(row, "tag", "cheap-fixture")
    assert sync.run(KEYS).count == 1
    for invalid in ([], [ROW, ROW], [{"error": True}], [dict(ROW, connection={})]):
        api.rows = invalid
        assert sync.run(KEYS).outcome == "failed"
        assert repo.get_proxy(KEYS.profile_id, "42").tag == "cheap-fixture"
    original = repo.get_proxy(SELLER.profile_id, "42")
    assert original.tag == "ISP-4" and original.password_encrypted == previous
    assert not repo.sync_history(SELLER.profile_id)
    out = tmp_path / "mix.csv"
    ExportService(repo).run(out, [original, row])
    content = out.read_text(encoding="utf-8-sig")
    assert "Proxy-Seller" in content and "Proxy-Cheap" in content and "dummy-password" not in content


def test_mixed_list_filter_and_panel(qtbot, database, monkeypatch):
    repo, api = seed(database, monkeypatch)
    sync = SyncService(database)
    original = sync.run
    def run(keys, cancel):
        if keys == SELLER:
            raise RuntimeError("isolated")
        return original(keys, cancel)
    monkeypatch.setattr(sync, "run", run)
    window = MainWindow(repo, Mock(load=Mock(return_value=SELLER)), sync)
    qtbot.addWidget(window)
    window.proxy_cheap.store = Mock(load=Mock(return_value=KEYS))
    window.cheap_changed()
    window.start_sync()
    qtbot.waitUntil(lambda: window.worker is None)
    assert "同步失败" in window.statusBar().currentMessage() and "同步完成" in window.statusBar().currentMessage()
    page = window.proxies
    assert len(page.model.rows) == 2
    page.vendor.setCurrentText("Proxy-Cheap")
    assert [r.profile_id for r in page.model.rows] == [KEYS.profile_id]
    page.vendor.setCurrentText("Proxy-Seller")
    assert [r.profile_id for r in page.model.rows] == [SELLER.profile_id]
    dialog = AddPanelClientDialog(None, (Inbound(1, "in", "Fixture", "vless"),), window.panel_proxy_choices())
    qtbot.addWidget(dialog)
    dialog.source.setCurrentText("Proxy-Cheap")
    assert dialog.saved_proxy.count() == 2
    dialog.saved_proxy.setCurrentIndex(1)
    assert dialog.draft().endpoint.outbound("test")["settings"]["servers"][0] == {
        "address": "192.0.2.15", "port": 1080, "users": [{"user": "fixture", "pass": "dummy-password"}]}
    dialog.protocol.setCurrentIndex(1)
    assert dialog.port.value() == 8000
    dialog.source.setCurrentText("Proxy-Seller")
    assert not dialog.password.text() and not dialog.submit.isEnabled()
    dialog.saved_proxy.setCurrentIndex(1)
    assert dialog.host.text() == "192.0.2.1"


def test_async_purchase_resyncs_only_cheap(qtbot, database, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox
    from proxy_manager.ui import main_window

    repo, api = seed(database, monkeypatch)
    seller_before = repo.get_proxy(SELLER.profile_id, "42").password_encrypted
    monkeypatch.setattr(main_window, "CheapCheckout", lambda directory, keys: api.checkout(directory))
    monkeypatch.setattr(cheap_purchase_dialog, "_confirm", lambda *args: True)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    window = MainWindow(repo, Mock(load=Mock(return_value=SELLER)), SyncService(database))
    qtbot.addWidget(window)
    window.proxy_cheap.store = Mock(load=Mock(return_value=KEYS))
    window.cheap_changed()
    window.proxies.vendor.setCurrentText("Proxy-Cheap")
    timer = QTimer(window)
    def drive():
        form = QApplication.activeModalWidget()
        if isinstance(form, cheap_purchase_dialog.CheapPurchaseDialog) and not form.busy:
            if form.buy.isEnabled():
                form.buy.click()
            elif form.check.isEnabled():
                form.check.click()
            else:
                form.reject()
    timer.timeout.connect(drive)
    timer.start(20)
    QTimer.singleShot(5000, window, lambda: QApplication.activeModalWidget() and QApplication.activeModalWidget().reject())
    window.open_isp_purchase()
    timer.stop()
    qtbot.waitUntil(lambda: window.worker is None)
    assert [path for path, _ in api.calls][-2:] == [ORDER + "/execute", "/proxies"]
    assert len(repo.list_proxies(KEYS.profile_id)) == 1
    assert not repo.sync_history(SELLER.profile_id)
    assert repo.get_proxy(SELLER.profile_id, "42").password_encrypted == seller_before
    assert any(op.action == "cheap_purchase" and op.outcome == "success" for op in repo.operations())


@pytest.mark.parametrize("connection", [
    {"connectIp": "gateway.example.test", "httpPort": "8080"},
    {"publicIp": "192.0.2.7", "httpPort": 8080},
])
def test_http_only_and_hostname(qtbot, database, monkeypatch, connection):
    repo, api = seed(database, monkeypatch)
    api.rows = [dict(ROW, connection=connection)]
    assert SyncService(database).run(KEYS).count == 1
    dialog = AddPanelClientDialog(None, (Inbound(1, "in", "Fixture", "vless"),), repo.list_proxies(KEYS.profile_id))
    qtbot.addWidget(dialog)
    dialog.source.setCurrentText("Proxy-Cheap")
    dialog.saved_proxy.setCurrentIndex(1)
    assert dialog.draft().endpoint.protocol == "http" and dialog.port.value() == 8080


def test_live_shape_sync_and_reject_partial_snapshot(database, monkeypatch):
    from proxy_manager.ui.main_window import sync_error_label

    repo, api = seed(database, monkeypatch)
    service = SyncService(database)
    api.rows = {"proxies": [ROW, dict(ROW, id=43)]}
    assert service.run(KEYS).count == 2
    assert api.calls == [("/proxies", None)]
    row = repo.get_proxy(KEYS.profile_id, "42")
    repo.save_annotation(row, "tag", "local")
    for invalid in ({"proxies": None}, {"proxies": [ROW], "nextPage": 2},
                    {"proxies": [ROW], "success": False}, {"proxies": []},
                    {"proxies": [ROW, dict(ROW, id=43, connection={})]}):
        api.rows = invalid
        result = service.run(KEYS)
        assert result.outcome == "failed"
        assert "余额" not in sync_error_label(result.reason)
        assert len(repo.list_proxies(KEYS.profile_id)) == 2
        assert repo.get_proxy(KEYS.profile_id, "42").tag == "local"
    assert repo.get_proxy(SELLER.profile_id, "42").tag == "ISP-4"


@pytest.mark.parametrize("reason", ["cheap_response", "cheap_invalid_response"])
def test_proxy_list_errors_are_not_balance_errors(reason):
    from proxy_manager.ui.main_window import sync_error_label

    assert "代理列表" in sync_error_label(reason)
