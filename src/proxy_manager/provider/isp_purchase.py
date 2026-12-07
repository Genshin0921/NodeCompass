"""Fixed Proxy-Seller v2 operations for ISP purchases paid from balance."""
from dataclasses import dataclass, field
from decimal import Decimal
import json
import re
from time import monotonic
from urllib.parse import quote

import httpx

from proxy_manager.logging_config import suppress_http_diagnostics
from proxy_manager.provider.client import ORIGIN, validate_key
from proxy_manager.provider.errors import ProviderError


_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,80}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_MONEY = re.compile(r"[0-9]{1,14}(?:\.[0-9]{1,8})?")
_MAX_RESPONSE = 4 * 1024 * 1024


@dataclass(frozen=True)
class ISPCatalog:
    countries: tuple[tuple[str, str], ...]
    periods: tuple[tuple[str, str], ...]
    targets: tuple[str, ...]


@dataclass(frozen=True)
class ISPOrder:
    country: str
    period: str
    quantity: int
    target: str
    coupon: str = field(default="", repr=False)

    def payload(self):
        if (not _IDENTIFIER.fullmatch(self.country) or not _IDENTIFIER.fullmatch(self.period)
                or type(self.quantity) is not int or not 1 <= self.quantity <= 99999
                or not 1 <= len(self.target) <= 120 or not self.target.isprintable()
                or self.coupon and (len(self.coupon) > 120 or not self.coupon.isprintable())):
            raise ProviderError("order_input")
        body = {"sectionCode": "isp", "paymentId": "balance", "countryId": self.country,
                "periodId": self.period, "quantity": self.quantity, "customTargetName": self.target}
        if self.coupon:
            body["coupon"] = self.coupon
        return body


@dataclass(frozen=True)
class ISPQuote:
    total: Decimal
    currency: str
    balance: Decimal
    coupon_savings: Decimal
    base_total: Decimal
    warning: bool = False


@dataclass(frozen=True)
class OrderReceipt:
    order_id: str
    total: Decimal


def _money(value):
    if type(value) not in {int, Decimal, str} or not _MONEY.fullmatch(str(value)):
        raise ProviderError("invalid_response")
    return Decimal(value)


def _choices(rows):
    if not isinstance(rows, list) or not 0 < len(rows) <= 1000:
        raise ProviderError("invalid_response")
    choices = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ProviderError("invalid_response")
        ident, name = row.get("id"), row.get("name")
        if (not isinstance(ident, str) or not _IDENTIFIER.fullmatch(ident) or ident in choices
                or not isinstance(name, str) or not 1 <= len(name) <= 120 or not name.isprintable()):
            raise ProviderError("invalid_response")
        choices[ident] = name
    return tuple(choices.items())


def _data(payload):
    if not isinstance(payload, dict):
        raise ProviderError("invalid_response")
    errors = payload.get("errors")
    if (payload.get("status") == "error" and payload.get("data") is None
            and isinstance(errors, list) and errors and all(isinstance(item, dict) for item in errors)):
        messages = " ".join(str(item.get("message", ""))[:512].lower() for item in errors[:10])
        if "coupon" in messages or "promo code" in messages or "promocode" in messages:
            raise ProviderError("coupon_rejected")
        if "balance" in messages and any(word in messages for word in ("insufficient", "not enough", "low")):
            raise ProviderError("insufficient_balance")
        if "incorrect goal" in messages:
            raise ProviderError("order_target")
        raise ProviderError("order_rejected")
    if payload.get("status") != "success" or errors != [] or not isinstance(payload.get("data"), dict):
        raise ProviderError("invalid_response")
    return payload["data"]


class ISPPurchaseClient:
    def __init__(self, key, *, transport=None):
        validate_key(key)
        suppress_http_diagnostics()
        self._base = f"{ORIGIN}/personal/api/v2/{quote(key, safe='')}/"
        self._http = httpx.Client(follow_redirects=False, trust_env=False, verify=True, transport=transport,
                                  timeout=httpx.Timeout(15, connect=8),
                                  headers={"Accept": "application/json", "Accept-Encoding": "identity"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def catalog(self):
        result = self._request("GET", "reference/list/isp").get("items")
        if not isinstance(result, dict):
            raise ProviderError("invalid_response")
        countries, periods = _choices(result.get("country")), _choices(result.get("period"))
        try:
            targets = self._request("GET", "order/list", params={"limit": 1}).get("targets")
        except ProviderError:
            targets = None
        if not isinstance(targets, list):
            targets = []
        return ISPCatalog(countries, periods, tuple(dict.fromkeys(
            value for value in targets[:1000] if isinstance(value, str) and 0 < len(value) <= 120
            and value.isprintable()
        )))

    def quote(self, order):
        body = order.payload()
        result = self._calculate(body, order.quantity)
        total, currency, balance, warning = result
        if not order.coupon:
            return ISPQuote(total, currency, balance, Decimal(0), total, warning)

        body.pop("coupon")
        base_total, base_currency, _, _ = self._calculate(body, order.quantity)
        if base_currency != currency:
            raise ProviderError("invalid_response")
        if total >= base_total:
            raise ProviderError("coupon_no_discount")
        return ISPQuote(total, currency, balance, base_total - total, base_total, warning)

    def _calculate(self, body, quantity):
        data = self._request("POST", "order/calc", body=body)
        currency = data.get("currency")
        if (not isinstance(currency, str) or not _CURRENCY.fullmatch(currency)
                or type(data.get("quantity")) is not int or data["quantity"] != quantity):
            raise ProviderError("invalid_response")
        return _money(data.get("total")), currency, _money(data.get("balance")), bool(data.get("warning"))

    def submit(self, order):
        body = order.payload()
        try:
            data = self._request("POST", "order/make", body=body)
            order_id = data.get("orderId")
            if not isinstance(order_id, str) or not _IDENTIFIER.fullmatch(order_id):
                raise ProviderError("invalid_response")
            return OrderReceipt(order_id, _money(data.get("total")))
        except ProviderError as error:
            if error.kind in {"coupon_rejected", "insufficient_balance", "order_target", "order_rejected",
                              "rate_limited"}:
                raise
            raise ProviderError("order_unknown") from None

    def _request(self, method, path, *, params=None, body=None):
        deadline = monotonic() + 30
        try:
            with self._http.stream(method, self._base + path, params=params, json=body) as response:
                if response.status_code == 429:
                    raise ProviderError("rate_limited")
                if response.status_code != 200:
                    raise ProviderError("http_error", response.status_code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProviderError("invalid_response")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if monotonic() > deadline:
                        raise ProviderError("timeout")
                    raw.extend(chunk)
                    if len(raw) > _MAX_RESPONSE:
                        raise ProviderError("invalid_response")
                return _data(json.loads(raw, parse_float=Decimal))
        except httpx.TimeoutException:
            raise ProviderError("timeout") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("transport_error") from None
        except (ValueError, RecursionError):
            raise ProviderError("invalid_response") from None
