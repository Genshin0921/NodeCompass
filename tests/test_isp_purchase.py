from dataclasses import replace
from decimal import Decimal
import json

import httpx
import pytest

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.isp_purchase import ISPCatalog, ISPOrder, ISPQuote, ISPPurchaseClient, OrderReceipt
from proxy_manager.security.credentials import StoredCredential
from proxy_manager.services.isp_checkout import CompletedPurchase, ISPCheckout, SavedISPOrder


KEY = StoredCredential("fixture-profile", "fixture-key")
ORDER = ISPOrder("USA", "1m", 2, "Example", "fixture-coupon")


def envelope(data):
    return httpx.Response(200, json={"status": "success", "data": data, "errors": []})


class Supplier:
    def __init__(self):
        self.requests = []
        self.with_coupon = 7.50
        self.balance = 20
        self.coupon_invalid = False
        self.make_outcome = "success"
        self.receipt_total = 7.50

    def __call__(self, request):
        assert request.url.host == "proxy-seller.com"
        path = request.url.path.split("/fixture-key/", 1)[1]
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, path, body))
        if path == "reference/list/isp":
            return envelope({"items": {
                "country": [{"id": "USA", "name": "United States"}],
                "period": [{"id": "1m", "name": "1 month"}],
            }})
        if path == "order/list":
            return envelope({"targets": ["Example"]})
        assert body["sectionCode"] == "isp" and body["paymentId"] == "balance"
        if path == "order/calc":
            if "coupon" in body and self.coupon_invalid:
                return httpx.Response(200, json={"status": "error", "data": None,
                                      "errors": [{"code": 1, "message": "Coupon fixture-coupon expired"}]})
            return envelope({"total": self.with_coupon if "coupon" in body else 10,
                             "balance": self.balance, "currency": "USD", "quantity": 2, "warning": ""})
        assert path == "order/make"
        if self.make_outcome == "timeout":
            raise httpx.ReadTimeout("secret in upstream diagnostics")
        if self.make_outcome == "bad gateway":
            return httpx.Response(502)
        if self.make_outcome == "malformed":
            return httpx.Response(200, json={"status": "success"})
        if self.make_outcome == "rate":
            return httpx.Response(429, headers={"Retry-After": "2"})
        return envelope({"orderId": "123", "total": self.receipt_total})

    def client(self, key):
        return ISPPurchaseClient(key, transport=httpx.MockTransport(self))

    def paid_requests(self):
        return [request for request in self.requests if request[1] == "order/make"]


def test_catalog_and_coupon_quote_are_read_operations_and_same_terms_are_submitted_once(tmp_path):
    supplier = Supplier()
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    assert checkout.catalog() == ISPCatalog((("USA", "United States"),), (("1m", "1 month"),), ("Example",))
    quote = checkout.quote(ORDER)
    assert quote == ISPQuote(Decimal("7.50"), "USD", Decimal(20), Decimal("2.50"), Decimal(10))
    assert not supplier.paid_requests()
    assert checkout.checkout(ORDER, quote) == CompletedPurchase(OrderReceipt("123", Decimal("7.50")), True)
    assert supplier.paid_requests() == [("POST", "order/make", ORDER.payload())]
    assert not checkout.pending.exists()
    assert checkout.last_order() == SavedISPOrder(ORDER.country, ORDER.period, ORDER.target, ORDER.coupon)
    assert ORDER.coupon.encode() not in checkout.preferences.read_bytes()
    another_account = ISPCheckout(tmp_path, StoredCredential("other-profile", "other-key"))
    assert another_account.last_order() is None
    assert all("fixture-coupon" not in repr(path) for _, path, _ in supplier.requests)


@pytest.mark.parametrize(("change", "problem"), [
    ({"with_coupon": 8}, "quote_changed"),
    ({"with_coupon": 10}, "coupon_no_discount"),
    ({"balance": 1}, "insufficient_balance"),
    ({"coupon_invalid": True}, "coupon_rejected"),
])
def test_price_balance_or_coupon_changes_prevent_charge(tmp_path, change, problem):
    supplier = Supplier()
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    quote = checkout.quote(ORDER)
    for attr, value in change.items():
        setattr(supplier, attr, value)
    with pytest.raises(ProviderError, match=f"^{problem}$"):
        checkout.checkout(ORDER, quote)
    assert not supplier.paid_requests()
    assert not checkout.pending.exists()


@pytest.mark.parametrize("outcome", ["timeout", "bad gateway", "malformed"])
def test_ambiguous_post_persists_local_block_across_checkout_instances(tmp_path, outcome):
    supplier = Supplier()
    supplier.make_outcome = outcome
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    quote = checkout.quote(ORDER)
    with pytest.raises(ProviderError, match="^order_unknown$") as error:
        checkout.checkout(ORDER, quote)
    assert "secret" not in str(error.value) and "fixture-key" not in str(error.value)
    assert checkout.pending.exists() and "fixture" not in checkout.pending.read_text()
    other = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    with pytest.raises(ProviderError, match="^order_pending$"):
        other.checkout(ORDER, quote)
    assert len(supplier.paid_requests()) == 1


def test_rate_limit_no_retry_and_receipt_amount_difference_preserves_review(tmp_path):
    supplier = Supplier()
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    quote = checkout.quote(ORDER)
    supplier.make_outcome = "rate"
    with pytest.raises(ProviderError, match="^rate_limited$"):
        checkout.checkout(ORDER, quote)
    assert len(supplier.paid_requests()) == 1 and not checkout.pending.exists()
    supplier.make_outcome = "success"
    supplier.receipt_total = 9
    with pytest.raises(ProviderError, match="^receipt_mismatch$"):
        checkout.checkout(ORDER, quote)
    assert len(supplier.paid_requests()) == 2 and checkout.pending.exists()


def test_ui_guards_payment_and_requires_requote_after_edit(qtbot, tmp_path, monkeypatch):
    from proxy_manager.ui import isp_purchase_dialog

    supplier = Supplier()
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    audit = []
    allow_charge = False

    def do_job(action, finished, _):
        finished(action())

    def confirm(*_):
        return allow_charge

    monkeypatch.setattr(isp_purchase_dialog, "_confirm", confirm)
    dialog = isp_purchase_dialog.ISPPurchaseDialog(None, checkout, do_job, audit.append)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.load()
    dialog.country.setCurrentIndex(1)
    dialog.period.setCurrentIndex(1)
    dialog.quantity.setValue(2)
    dialog.target.setEditText("Example")
    dialog.coupon.setText(ORDER.coupon)
    dialog.apply_coupon.click()
    assert "优惠" in dialog.quote_label.text() and dialog.buy.isEnabled()
    dialog.buy.click()
    assert not supplier.paid_requests()
    dialog.coupon.clear()
    assert not dialog.buy.isEnabled()
    dialog.check.click()
    assert dialog.approved[0] == replace(ORDER, coupon="")
    dialog.coupon.setText(ORDER.coupon)
    dialog.apply_coupon.click()
    allow_charge = True
    dialog.buy.click()
    assert len(supplier.paid_requests()) == 1 and audit == ["success"]
    assert not dialog.buy.isEnabled() and dialog.sync.isVisible()

    next_dialog = isp_purchase_dialog.ISPPurchaseDialog(None, checkout, do_job, audit.append)
    qtbot.addWidget(next_dialog)
    next_dialog.show()
    next_dialog.load()
    assert next_dialog.country.currentText() == "美国"
    assert next_dialog.period.currentText() == "1个月"
    assert next_dialog.target.currentText() == ORDER.target
    assert next_dialog.coupon.text() == ORDER.coupon
    assert next_dialog.quantity.value() == 1
    assert next_dialog.last_order_note.isVisible()
    assert "上次购买成功" in next_dialog.last_order_note.text()
    assert not next_dialog.buy.isEnabled()
    assert len(supplier.paid_requests()) == 1

    updated_catalog = ISPCatalog((("CAN", "Canada"),), (("3m", "3 Months"),), ())
    next_dialog.show_catalog((updated_catalog, checkout.last_order()))
    assert next_dialog.country.currentData() is None and next_dialog.period.currentData() is None
    assert "不可选" in next_dialog.status.text()
    assert next_dialog.coupon.text() == ORDER.coupon and not next_dialog.buy.isEnabled()


def test_purchase_labels_keep_vendor_ids_independent_of_language():
    from proxy_manager.display_labels import purchase_country_label, rental_period_label

    assert purchase_country_label("HKG", "Hong Kong") == "中国香港特别行政区"
    assert purchase_country_label("UKR", "Ukraine") == "乌克兰"
    assert purchase_country_label("XXX", "Unknown") == "供应商国家代码 XXX"
    assert rental_period_label("14d", "14 Days") == "14天"
    assert rental_period_label("2w") == "2周"
    assert rental_period_label("reference-id", "3 Months") == "3个月"
    assert rental_period_label("1Y") == "1年"


def test_order_recall_ignores_failed_purchase_and_corrupt_data(tmp_path):
    supplier = Supplier()
    checkout = ISPCheckout(tmp_path, KEY, client_factory=supplier.client)
    checkout.checkout(ORDER, checkout.quote(ORDER))
    remembered = checkout.last_order()
    different = replace(ORDER, target="Elsewhere", coupon="")
    quote = checkout.quote(different)
    supplier.make_outcome = "timeout"
    with pytest.raises(ProviderError, match="^order_unknown$"):
        checkout.checkout(different, quote)
    assert checkout.last_order() == remembered
    checkout.preferences.write_bytes(b"corrupt")
    assert checkout.last_order() is None
