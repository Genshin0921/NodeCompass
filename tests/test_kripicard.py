from datetime import datetime
from dataclasses import replace
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from PySide6.QtCore import QAbstractAnimation, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QAbstractItemView

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.kripicard import KripiCardClient, Transaction, TransactionHistory, CardBalance, monthly_spending
from proxy_manager.ui.pages.kripicard import KripiCardPage, _transaction_reason


KEY = "fixture-kripicard-key"
CARD_ID = "fixture-card"
NUMBER = "4111111111111111"
CVV = "012"
OTP_MERCHANT = "Verification code 333777"


class Fixture:
    def __init__(self, *, balance_known=True):
        self.requests = []
        self.balance_known = balance_known
        self.history_status = 200

    def client(self, key):
        return KripiCardClient(key, transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        assert request.url.host == "appapi.kripicard.com" and request.method == "POST"
        operation = request.url.path.removeprefix("/api/external/cards/")
        params = json.loads(request.content)
        assert params == ({"api_key": KEY} if operation == "list" else {"api_key": KEY, "card_id": CARD_ID})
        self.requests.append(operation)
        balance = {"balance": 12.82 if self.balance_known else 0, "balance_known": self.balance_known,
                   "balance_source": "confirmed" if self.balance_known else "unknown",
                   "balance_as_of": "2026-04-12T10:46:03.000Z" if self.balance_known else None}
        if operation == "list":
            data = {"data": [{"card_id": CARD_ID, "name_on_card": "Fixture Name", "last4": "1111",
                              "card_brand": "Visa", "status": "active",
                              "created_at": "2026-04-11T18:00:00Z", **balance}]}
        elif operation == "carddetails":
            data = {"card_number": NUMBER, "expiry": "01/32", "cvv": CVV, "status": "active", **balance}
        else:
            assert operation == "transactions"
            if self.history_status != 200:
                return httpx.Response(self.history_status)
            data = {"data": {"card_id": CARD_ID, **balance, "total_transactions": 3, "transactions": [
                {"date": "2026-04-12 10:44:00", "type": "Authorize", "merchant": "Fixture Merchant",
                 "status": "failed", "amount": 2.18, "currency": "USD", "reason": "Insufficient funds",
                 "reason_code": "insufficient_funds"},
                {"date": "2026-04-12T18:00:00.000Z", "type": "OTP", "merchant": OTP_MERCHANT,
                 "status": "success", "amount": 0, "currency": "USD", "reason": "333777",
                 "reason_code": "333777"},
            ]}}
        return httpx.Response(200, json={"success": True, **data})


def test_documented_read_only_operations_and_explicit_reveal():
    fixture = Fixture()
    with fixture.client(KEY) as client:
        card, = client.list_cards()
        ordinary = client.get_card(card)
        visible = client.get_card(card, reveal=True)
        history = client.transactions(card)
    assert card.name == "Fixture Name" and card.last4 == "1111"
    assert ordinary.balance.amount == Decimal("12.82") and ordinary.expiry == "01/32"
    assert ordinary.secrets.number == ordinary.secrets.cvv == ""
    assert visible.secrets.number == NUMBER and visible.secrets.cvv == CVV
    assert NUMBER not in repr(visible) and CVV not in repr(visible.secrets)
    assert history.rows[0].amount == Decimal("2.18") and history.partial
    assert history.rows[0].reason_code == "insufficient_funds"
    assert history.rows[1].merchant == OTP_MERCHANT
    assert "333777" not in repr(history.rows[1])
    assert not history.rows[1].reason and not history.rows[1].reason_code
    assert fixture.requests == ["list", "carddetails", "carddetails", "transactions"]


def test_unknown_balance_is_not_zero():
    fixture = Fixture(balance_known=False)
    with fixture.client(KEY) as client:
        card, = client.list_cards()
        assert card.balance.amount is None
        assert client.get_card(card).balance.amount is None
        assert client.transactions(card).balance.amount is None


def test_card_list_colors_active_deleted_and_neutral(qtbot):
    fixture = Fixture()
    with fixture.client(KEY) as client:
        active, = client.list_cards()
    page = KripiCardPage(lambda *_: None, store=Mock(load=Mock(return_value=None)))
    qtbot.addWidget(page)
    page.show_cards((active, replace(active, status="deleted"), replace(active, status="frozen")))
    assert page.cards.item(0).foreground().color().name() == "#15653d"
    assert page.cards.item(1).foreground().color().name() == "#a72a30"
    assert not page.cards.item(2).data(Qt.ItemDataRole.ForegroundRole)


def test_redirect_never_forwards_api_key():
    requests = []

    def respond(request):
        requests.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://untrusted.test/"})

    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError, match="^redirect$"):
            client.list_cards()
    assert requests == ["appapi.kripicard.com"]


def test_card_secret_response_must_match_selected_card_tail():
    fixture = Fixture()

    def respond(request):
        result = fixture.respond(request)
        if request.url.path.endswith("/carddetails"):
            return httpx.Response(200, json={**result.json(), "card_number": "4111111111111112"})
        return result

    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        card, = client.list_cards()
        with pytest.raises(ProviderError, match="^response$") as error:
            client.get_card(card, reveal=True)
    assert "4111111111111112" not in str(error.value)


def test_page_shows_complete_card_face_and_clears_when_hidden(qtbot):
    fixture = Fixture()
    store = Mock()
    store.load.return_value = SimpleNamespace(key=KEY)
    page = KripiCardPage(lambda action, done, _: done(action()), store=store, client_factory=fixture.client)
    qtbot.addWidget(page)
    page.show()
    page.load_cards()  # Same entry point scheduled by the application on startup.
    assert page.cards.count() == 1 and page.detail_stack.currentIndex() == 0
    assert "2026-04-12" in page.cards.item(0).text()
    assert page.summary_values[2][0].text() == "US$12.82"
    assert page.summary_values[3][0].text() == "—"
    assert "Visa" not in page.cards.item(0).text()
    qtbot.mouseClick(page.cards.viewport(), Qt.MouseButton.LeftButton,
                     pos=page.cards.visualItemRect(page.cards.item(0)).center())
    assert page.detail.isVisible() and page.detail.window() is page.window()
    assert page.holder.text() == "Fixture Name" and page.expiry.text() == "01/32"
    assert page.balance.text().startswith("12.82 USD")
    assert page.card_number.text().replace(" ", "") == NUMBER and page.cvv.text() == CVV
    assert page.brand.text() == "Visa" and page.card_id.text() == CARD_ID
    assert page.table.rowCount() == 2 and "部分记录" in page.transaction_status.text()
    assert "北京时间" in page.table.horizontalHeaderItem(0).text()
    assert page.table.item(0, 0).text() == "2026-04-12 18:44:00"
    assert page.table.item(1, 0).text() == "2026-04-13 02:00:00"
    assert page.table.item(0, 5).text() == "余额不足"
    assert "Insufficient funds" in page.table.item(0, 5).toolTip()
    assert page.table.item(0, 2).text() == "Fixture Merchant"
    assert page.table.item(1, 1).text() == "验证码验证"
    assert page.table.item(1, 2).text() == OTP_MERCHANT
    assert OTP_MERCHANT in page.table.item(1, 2).toolTip()
    assert page.table.item(1, 5).text() == "—"
    assert fixture.requests == ["list", "transactions", "carddetails", "transactions"]
    page.hide()
    assert page.table.rowCount() == 0 and page.cards.count() == 1
    assert NUMBER != page.card_number.text().replace(" ", "") and page.cvv.text() != CVV
    store.save.assert_not_called()


def test_refresh_transactions_only_and_preserves_last_result_on_failure(qtbot):
    fixture = Fixture()
    store = Mock()
    store.load.return_value = SimpleNamespace(key=KEY)
    page = KripiCardPage(lambda action, done, _: done(action()), store=store, client_factory=fixture.client)
    qtbot.addWidget(page)
    page.show()
    page.load_cards()
    page.cards.setCurrentRow(0)
    assert page.refresh_transactions.isEnabled()
    fixture.requests.clear()
    fixture.history_status = 429
    page.refresh_transactions.click()
    assert fixture.requests == ["transactions"]
    assert page.table.rowCount() == 2 and "限制" in page.transaction_status.text()
    fixture.history_status = 200
    page.refresh_transactions.click()
    assert fixture.requests == ["transactions", "transactions"]
    assert page.card_number.text().replace(" ", "") == NUMBER and page.cvv.text() == CVV
    assert page.table.rowCount() == 2 and "部分记录" in page.transaction_status.text()


@pytest.mark.parametrize(("reason", "code", "display"), [
    ("Authorization placed - awaiting settlement", "approved", "已授权，等待结算"),
    ("Authorization placed — awaiting settlement", "", "已授权，等待结算"),
    ("Card verification", "", "卡片验证"),
    ("", "insufficient_funds", "余额不足"),
    ("  Card expired.  ", "", "卡片已过期"),
    ("Provider-specific reason", "unrecognized", "Provider-specific reason"),
    ("请联系商户", "", "请联系商户"),
    ("", "", ""),
])
def test_transaction_reason_localization_fallback(reason, code, display):
    assert _transaction_reason(reason, code) == display


def test_otp_can_display_fixed_verification_label_without_repeating_code_in_reason():
    fixture = Fixture()

    def respond(request):
        response = fixture.respond(request)
        if request.url.path.endswith("/transactions"):
            payload = response.json()
            payload["data"]["transactions"][1]["reason_code"] = "verification"
            return httpx.Response(200, json=payload)
        return response

    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        card, = client.list_cards()
        verification = client.transactions(card).rows[1]
    assert verification.merchant == OTP_MERCHANT and not verification.reason_code
    assert _transaction_reason(verification.reason, verification.reason_code) == "卡片验证"


@pytest.mark.parametrize(("view_name", "scroll_name"), [
    ("cards", "card_scroll"),
    ("table", "transaction_scroll"),
])
def test_kripicard_views_scroll_smoothly_and_reverse(qtbot, monkeypatch, view_name, scroll_name):
    page = KripiCardPage(lambda *_: None, store=Mock())
    qtbot.addWidget(page)
    page.resize(1000, 680)
    if view_name == "cards":
        page.cards.addItems([f"Card {i}" for i in range(100)])
    else:
        page.table.setRowCount(100)
        page.detail_stack.setCurrentWidget(page.detail)
    page.show()
    view = getattr(page, view_name)
    scroll = getattr(page, scroll_name)
    bar = view.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 500)
    assert view.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    monkeypatch.setattr(QApplication, "wheelScrollLines", lambda: 3)
    viewport = view.viewport()

    def wheel(*, steps=0, pixels=0):
        point = viewport.rect().center()
        event = QWheelEvent(QPointF(point), QPointF(viewport.mapToGlobal(point)), QPoint(0, pixels),
                            QPoint(0, steps), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(viewport, event)

    distance = 3 * scroll.pixels_per_line
    wheel(steps=-120)
    wheel(steps=-120)
    assert bar.value() == 0 and scroll.animation.endValue() == 2 * distance
    scroll.animation.setCurrentTime(70)
    current = bar.value()
    assert 0 < current < 2 * distance
    wheel(steps=120)
    assert scroll.animation.endValue() == max(0, current - distance)
    qtbot.waitUntil(lambda: scroll.animation.state() == QAbstractAnimation.State.Stopped)
    assert bar.value() == max(0, current - distance)
    before = bar.value()
    wheel(pixels=-17)
    assert bar.value() == before + 17
    assert scroll.animation.state() == QAbstractAnimation.State.Stopped


def test_settings_only_credentials_and_manual_refresh(qtbot):
    fixture = Fixture()
    store = Mock()
    store.load.return_value = None
    page = KripiCardPage(lambda action, done, _: done(action()), store=store, client_factory=fixture.client)
    qtbot.addWidget(page)
    qtbot.addWidget(page.settings)
    page.load_cards()
    assert not fixture.requests
    assert "系统设置" in page.status.text()
    assert not page.isAncestorOf(page.settings.key)
    store.load.return_value = SimpleNamespace(key=KEY)
    page.settings.key.setText(KEY)
    page.settings.save_key.click()
    store.save.assert_called_once_with(KEY)
    assert not page.settings.key.text() and page.cards.count() == 1
    assert fixture.requests == ["list", "transactions"]
    page.refresh.click()
    assert fixture.requests == ["list", "transactions"] * 2
    page.settings.clear_key.click()
    store.delete.assert_called_once()
    assert page.cards.count() == 0


def test_monthly_spending_uses_beijing_boundary_and_successful_authorizations():
    now = datetime.fromisoformat("2026-05-02T00:00:00+08:00")
    rows = tuple(Transaction(date, kind, "Merchant", Decimal("2.18"), currency, status, "")
                 for date, kind, currency, status in (
                     ("2026-04-30 15:59:59", "Authorize", "USD", "success"),
                     ("2026-04-30T16:00:00Z", "Authorize", "USD", "success"),
                     ("2026-05-01T09:00:00+08:00", "Authorize", "USD", "pending"),
                     ("2026-05-01T09:00:00+08:00", "OTP", "USD", "success"),
                 ))
    assert monthly_spending([TransactionHistory(rows, CardBalance(), False)], now) == (Decimal("2.18"), 1)
    assert monthly_spending([TransactionHistory(rows, CardBalance(), True)], now) is None


@pytest.mark.parametrize(("error", "kind"), [
    (httpx.ConnectTimeout, "connect_timeout"), (httpx.ReadTimeout, "read_timeout"),
    (httpx.WriteTimeout, "timeout"),
])
def test_only_one_retry_and_redacted_timeout(error, kind):
    respond = Mock(side_effect=error(KEY))
    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError) as caught:
            client.list_cards()
    assert caught.value.kind == kind and KEY not in str(caught.value)
    assert respond.call_count == 2


def test_timeout_retry_succeeds_without_changing_route(monkeypatch):
    proxy = Mock(side_effect=AssertionError("unexpected system proxy"))
    monkeypatch.setattr("proxy_manager.provider.kripicard._windows_proxy", proxy)
    respond = Mock(side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json={"success": True, "data": []})])
    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        assert client.list_cards() == ()
    assert respond.call_count == 2 and not proxy.called


@pytest.mark.parametrize("status", [401, 403, 429, 500, 302])
def test_http_status_not_retried(status):
    respond = Mock(return_value=httpx.Response(status))
    with KripiCardClient(KEY, transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ProviderError):
            client.list_cards()
    assert respond.call_count == 1


def test_virtual_card_proxy_is_client_local(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(httpx, "Client", factory)
    proxy = Mock(return_value="http://localhost:1234")
    monkeypatch.setattr("proxy_manager.provider.kripicard._windows_proxy", proxy)
    for system in (True, False):
        with KripiCardClient(KEY, use_system_proxy=system):
            kwargs = factory.call_args.kwargs
            assert kwargs["proxy"] == (proxy.return_value if system else None)
            assert kwargs["verify"] and not kwargs["trust_env"] and not kwargs["follow_redirects"]
    proxy.assert_called_once_with()


def test_virtual_card_route_persistence_and_failed_refresh(qtbot, tmp_path, monkeypatch):
    store = Mock()
    store.load.return_value = SimpleNamespace(key=KEY)
    fixture = Fixture()
    factory = Mock(side_effect=lambda key, **kwargs: fixture.client(key))
    monkeypatch.setattr("proxy_manager.ui.pages.kripicard.KripiCardClient", factory)
    def page():
        widget = KripiCardPage(lambda action, done, _: done(action()), store=store, directory=tmp_path)
        qtbot.addWidget(widget)
        qtbot.addWidget(widget.settings)
        return widget
    first = page()
    assert first.settings.connection.currentData() == "system"
    first.settings.connection.setCurrentIndex(1)
    assert not store.save.called and not store.load.called
    assert KEY not in (tmp_path / "kripicard.ini").read_text()
    second = page()
    second.load_cards()
    assert second.cards.count() == 1
    assert all(not call.kwargs["use_system_proxy"] for call in factory.call_args_list)
    second.cards.setCurrentRow(0)
    second.settings.connection.setCurrentIndex(0)
    fixture.respond = Mock(side_effect=httpx.ConnectTimeout("timeout"))
    second.load_cards()
    assert factory.call_args.kwargs["use_system_proxy"]
    assert "连接超时" in second.status.text()
    assert second.cards.count() == 1 and second.table.rowCount() == 2
