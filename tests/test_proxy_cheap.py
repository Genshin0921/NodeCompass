from base64 import b64decode
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import win32cred
from PySide6.QtWidgets import QLineEdit, QMessageBox

from proxy_manager.provider.proxy_cheap import ProxyCheapKeys, check_connection
from proxy_manager.security.proxy_cheap import ProxyCheapStore
from proxy_manager.ui.pages import provider_settings
from proxy_manager.ui.pages.settings import SettingsPage

KEYS = ProxyCheapKeys("fixture-cheap-key", "fixture-cheap-secret")


@pytest.mark.parametrize("code, body, expected", [
    (200, {"balance": 0}, "ok"), (200, {"balance": "1.50"}, "ok"),
    (200, {"balance": False}, "response"), (200, {"error": KEYS.secret}, "response"),
    (403, {}, "auth"), (401, {}, "auth"), (429, {}, "rate"), (500, {}, "http"),
    (302, {}, "redirect"),
])
def test_read_only_check(code, body, expected, caplog):
    calls = []

    def respond(request):
        calls.append(request.url)
        assert request.method == "GET"
        assert request.headers["X-Api-Key"] == KEYS.key
        assert request.headers["X-Api-Secret"] == KEYS.secret
        return httpx.Response(code, json=body, headers={"Location": "https://example.invalid/"})

    assert check_connection(KEYS, transport=httpx.MockTransport(respond)) == expected
    assert calls == ["https://api.proxy-cheap.com/account/balance"]
    for value in (KEYS.key, KEYS.secret):
        assert value not in caplog.text + repr(KEYS)


def test_no_error_payload_or_header_injection():
    def timeout(request):
        raise httpx.ReadTimeout(KEYS.secret)

    assert check_connection(KEYS, transport=httpx.MockTransport(timeout)) == "timeout"
    with pytest.raises(ValueError, match="invalid_credentials"):
        ProxyCheapKeys(KEYS.key, "bad\r\nheader")


def test_credential_round_trip():
    store = ProxyCheapStore("NodeCompass/test/" + uuid4().hex)
    assert store.load() is None
    try:
        store.save(KEYS)
        raw = win32cred.CredRead(store.target, win32cred.CRED_TYPE_GENERIC, 0)["CredentialBlob"]
        raw = b64decode(raw.decode("utf-16-le"), validate=True)
        for value in (KEYS.key, KEYS.secret):
            assert value.encode() not in raw and value.encode("utf-16-le") not in raw
        assert store.load() == KEYS
    finally:
        store.delete()
    assert store.load() is None


def test_switching_providers(qtbot, tmp_path, monkeypatch):
    store = Mock(load=Mock(return_value=None))
    seller = SettingsPage(tmp_path)
    check = Mock(return_value="ok")
    monkeypatch.setattr(provider_settings, "check_connection", check)
    cheap = provider_settings.ProxyCheapSettings(lambda job, done, msg: done(job()), store)
    group = provider_settings.ProviderSettings({"Proxy-Seller": seller, "Proxy-Cheap": cheap},
                                               default="Proxy-Seller")
    qtbot.addWidget(group)
    group.show()
    seller.key_input.setText("seller-fixture")
    group.selector.setCurrentText("Proxy-Cheap")
    assert cheap.isVisible() and not seller.isVisible() and not seller.key_input.text()
    assert cheap.key.echoMode() == cheap.secret.echoMode() == QLineEdit.EchoMode.Password
    cheap.key.setText(KEYS.key)
    cheap.check_button.click()
    check.assert_not_called()
    cheap.secret.setText(KEYS.secret)
    cheap.check_button.click()
    check.assert_called_once_with(KEYS)
    assert "未保存" in cheap.status.text()
    cheap.save_button.click()
    store.save.assert_called_once_with(KEYS)
    assert not cheap.key.text() and not cheap.secret.text()
    store.load.return_value = KEYS
    cheap.check_button.click()
    assert "成功" in cheap.status.text()
    cheap.secret.setText("fixture")
    group.selector.setCurrentText("Proxy-Seller")
    assert not cheap.secret.text() and seller.isVisible()
    group.selector.setCurrentText("Proxy-Cheap")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    cheap.remove_button.click()
    store.delete.assert_called_once()
