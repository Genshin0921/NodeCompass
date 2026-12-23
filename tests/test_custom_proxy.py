from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QDate, QTimer
from PySide6.QtWidgets import QApplication

from proxy_manager.provider.panel_provision import Inbound
from proxy_manager.provider.proxy_cheap import CUSTOM_PROFILE
from proxy_manager.services.sync import SyncService
from proxy_manager.storage.repositories import Repository
from proxy_manager.ui.custom_proxy import CustomProxyDialog
from proxy_manager.ui.main_window import MainWindow
from proxy_manager.ui.panel_add_client import AddPanelClientDialog


def fill(dialog, address="192.0.2.31", protocol="socks"):
    dialog.host.setText(address)
    dialog.port.setValue(9080)
    dialog.protocol.setCurrentIndex(dialog.protocol.findData(protocol))
    dialog.username.setText("fixture")
    dialog.password.setText("test-only")
    dialog.expires.setDate(QDate.currentDate())


@pytest.mark.parametrize("address,protocol", [("192.0.2.31", "socks"), ("2001:db8::1", "http")])
def test_custom_to_panel(qtbot, database, address, protocol):
    repo = Repository(database)
    window = MainWindow(repo, Mock(load=Mock(return_value=None)), SyncService(database))
    qtbot.addWidget(window)

    def save():
        dialog = QApplication.activeModalWidget()
        fill(dialog, address, protocol)
        dialog.submit.click()
        if dialog.isVisible():
            dialog.reject()

    QTimer.singleShot(0, save)
    window.proxies.custom_button.click()
    window.proxies.vendor.setCurrentText("自定义代理")
    assert len(window.proxies.model.rows) == 1
    window.reload()
    row, = window.panel_proxy_choices()
    assert row.profile_id == CUSTOM_PROFILE and row.password_encrypted and b"test-only" not in row.password_encrypted
    form = AddPanelClientDialog(None, [Inbound(1, "in", "Fixture", "vless")], [row])
    qtbot.addWidget(form)
    form.name.setText("fixture-1")
    form.source.setCurrentText("自定义代理")
    assert not form.submit.isEnabled()
    form.saved_proxy.setCurrentIndex(1)
    assert form.submit.isEnabled() and not form.protocol.isEnabled()
    assert form.host.text() == address and form.port.value() == 9080
    outbound, rule, client = form.draft().objects()
    assert outbound["protocol"] == protocol
    assert outbound["settings"]["servers"] == [
        {"address": address, "port": 9080, "users": [{"user": "fixture", "pass": "test-only"}]}]
    assert rule["outboundTag"] == outbound["tag"] and rule["user"] == [client["email"]]
    form.source.setCurrentText("Proxy-Seller")
    assert form.saved_proxy.count() == 1 and not form.password.text() and form.protocol.isEnabled()
    row.expires_on = date.today() - timedelta(days=1)
    form.source.setCurrentText("自定义代理")
    form.saved_proxy.setCurrentIndex(1)
    assert not form.submit.isEnabled() and not form.password.text()


def test_validation_and_duplicate(qtbot, database):
    repo = Repository(database)
    dialog = CustomProxyDialog(None, repo)
    qtbot.addWidget(dialog)
    fill(dialog, "bad")
    dialog.save()
    fill(dialog)
    dialog.password.clear()
    dialog.save()
    fill(dialog)
    dialog.expires.setDate(QDate.currentDate().addDays(-1))
    dialog.save()
    assert not repo.list_proxies(CUSTOM_PROFILE)
    fill(dialog)
    dialog.save()
    duplicate = CustomProxyDialog(None, repo)
    qtbot.addWidget(duplicate)
    fill(duplicate)
    duplicate.save()
    assert "已存在" in duplicate.message.text()
    assert len(repo.list_proxies(CUSTOM_PROFILE)) == 1


def test_custom_details_expiry(qtbot, database):
    from proxy_manager.ui.proxy_details_dialog import ProxyDetailsDialog

    repo = Repository(database)
    add = CustomProxyDialog(None, repo)
    qtbot.addWidget(add)
    fill(add)
    add.save()
    row, = repo.list_proxies(CUSTOM_PROFILE)
    form = ProxyDetailsDialog(row, repository=repo)
    qtbot.addWidget(form)
    form.expiry.setDate(QDate.currentDate().addDays(30))
    form.save.click()
    changed, = repo.list_proxies(CUSTOM_PROFILE)
    assert changed.expires_on == date.today() + timedelta(days=30)
    assert changed.password_encrypted == row.password_encrypted
    assert not repo.change_custom_expiry(row, date.today())
    row.profile_id = "seller"
    assert not repo.change_custom_expiry(row, date.today())
    normal = ProxyDetailsDialog(row, repository=repo)
    qtbot.addWidget(normal)
    assert not hasattr(normal, "expiry")


def test_expiry_refreshes_list_and_client_picker(qtbot, database):
    repo = Repository(database)
    dialog = CustomProxyDialog(None, repo)
    qtbot.addWidget(dialog)
    fill(dialog)
    dialog.save()
    window = MainWindow(repo, Mock(load=Mock(return_value=None)), SyncService(database))
    qtbot.addWidget(window)
    page = window.proxies
    for days, status in [(-1, "expired"), (7, "active")]:
        page.table.selectRow(0)

        def change():
            form = QApplication.activeModalWidget()
            form.expiry.setDate(QDate.currentDate().addDays(days))
            form.save.click()
            if form.isVisible():
                form.reject()

        QTimer.singleShot(0, change)
        page.detail_button.click()
        assert page.model.rows[0].status == status
        picker = AddPanelClientDialog(None, [Inbound(1, "in", "Fixture", "vless")], window.panel_proxy_choices())
        qtbot.addWidget(picker)
        picker.source.setCurrentText("自定义代理")
        picker.saved_proxy.setCurrentIndex(1)
        assert picker.submit.isEnabled() == (days > 0)
