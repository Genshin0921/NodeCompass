"""Proxy-Cheap static ISP checkout with a separate, durable uncertain-order marker."""
from dataclasses import dataclass, field
from decimal import Decimal
import re

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.proxy_cheap import CheapClient, amount
from .isp_checkout import PendingOrder


@dataclass(frozen=True)
class CheapOrder:
    plan: str
    country: str
    period: tuple[str, int]
    quantity: int
    region: str = ""
    city: str = ""
    isp: str = ""
    coupon: str = field(default="", repr=False)
    renew: bool = False

    def payload(self):
        unit, value = self.period
        if not (self.plan and re.fullmatch("[A-Z]{2}", self.country) and
                unit and type(value) is int and value > 0 and
                type(self.quantity) is int and 1 <= self.quantity <= 999 and type(self.renew) is bool):
            raise ProviderError("order_input")
        data = {"planId": self.plan, "quantity": self.quantity, "country": self.country,
                "period": {"unit": unit, "value": value}}
        for key, item in (("region", self.region), ("city", self.city), ("ispId", self.isp),
                          ("couponCode", self.coupon)):
            if item:
                data[key] = item
        return data


@dataclass(frozen=True)
class CheapQuote:
    order: CheapOrder
    total: Decimal
    original: Decimal
    discount: Decimal
    balance: Decimal = field(compare=False)


class CheapCheckout(PendingOrder):
    def __init__(self, directory, keys, *, transport=None):
        self.pending = directory / "proxy-cheap-purchase-pending"
        self.client = CheapClient(keys, transport=transport)

    def quote(self, order):
        data = self.client._request("price", order.payload())
        total = amount(data.get("finalPrice"))
        if data.get("currency") != "USD" or amount(data.get("finalPriceInCurrency", total)) != total:
            raise ProviderError("currency")
        if order.coupon and not any(isinstance(d, dict) and d.get("id") == "coupon"
                                    for d in data.get("appliedDiscounts") or []):
            raise ProviderError("coupon_rejected")
        return CheapQuote(order, total, amount(data.get("priceNoDiscounts")),
                          amount(data.get("discountAmount")), self.client.balance())

    def checkout(self, order, approved):
        if self.pending.exists():
            raise ProviderError("order_pending")
        fresh = self.quote(order)
        if fresh != approved:
            raise ProviderError("quote_changed")
        if fresh.balance < fresh.total:
            raise ProviderError("insufficient_balance")
        payload = order.payload()
        # Static Residential IPv4 execute examples specify traffic=1, without a unit.
        payload.update(autoExtend={"isEnabled": order.renew}, traffic=1)
        self._mark_pending()
        try:
            receipt = self.client._request("execute", payload)
            ident = str(receipt.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ident):
                raise ProviderError("order_unknown")
            paid = amount(receipt.get("totalPrice"))
        except Exception:
            raise ProviderError("order_unknown") from None
        if paid != approved.total:
            raise ProviderError("receipt_mismatch")
        self.clear_pending()
        return ident
