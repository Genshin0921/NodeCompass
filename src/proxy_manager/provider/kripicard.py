"""KripiCard standard-account read endpoints. No card or transaction writes."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import urllib.request
from time import monotonic

import httpx

from proxy_manager.logging_config import suppress_http_diagnostics
from proxy_manager.provider.errors import ProviderError


API_ROOT = "https://appapi.kripicard.com/api/external/cards"
MAX_RESPONSE = 2 * 1024 * 1024
CARD_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
CURRENCY = re.compile(r"[A-Z]{3}")
PAN = re.compile(r"[0-9]{13,19}")
PAN_IN_TEXT = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")
EXPIRY = re.compile(r"(?:0[1-9]|1[0-2])/[0-9]{2}(?:[0-9]{2})?")


@dataclass(frozen=True)
class CardBalance:
    amount: Decimal | None = None
    source: str = ""
    as_of: str = ""


@dataclass(frozen=True)
class CardSummary:
    card_id: str = field(repr=False)
    name: str = field(repr=False)
    last4: str
    status: str
    balance: CardBalance
    created_at: str = ""
    expiry: str = ""
    brand: str = ""
    card_type: str = ""


@dataclass(frozen=True)
class CardSecrets:
    number: str = field(default="", repr=False)
    cvv: str = field(default="", repr=False)


@dataclass(frozen=True)
class CardDetails:
    expiry: str
    status: str
    balance: CardBalance
    secrets_pending: bool
    secrets: CardSecrets = field(repr=False)


@dataclass(frozen=True)
class Transaction:
    date: str
    kind: str
    merchant: str = field(repr=False)
    amount: Decimal | None
    currency: str
    status: str
    reason: str = field(repr=False)
    reason_code: str = field(default="", repr=False)


@dataclass(frozen=True)
class TransactionHistory:
    rows: tuple[Transaction, ...] = field(repr=False)
    balance: CardBalance
    partial: bool


def _text(value, limit=120):
    return value if isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() else ""


def _money(value):
    if type(value) in {int, Decimal}:
        amount = Decimal(value)
        if amount.is_finite() and -12 <= amount.as_tuple().exponent and -10**12 < amount < 10**12:
            return amount
    return None


def _balance(row):
    amount = _money(row.get("balance")) if row.get("balance_known") is True else None
    return CardBalance(amount, _text(row.get("balance_source"), 32), _text(row.get("balance_as_of"), 48))


def _safe_description(value, secret):
    text = _text(value, 240)
    return PAN_IN_TEXT.sub("••••", text.replace(secret, "••••")) if text else ""


def _card_id(value):
    if not isinstance(value, str) or not CARD_ID.fullmatch(value):
        raise ProviderError("card_id")
    return value


def parse_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(
            timezone(timedelta(hours=8)))
    except (ValueError, OverflowError):
        return None


def monthly_spending(histories, now):
    """Gross successful USD merchant authorizations during the Beijing calendar month."""
    total, count = Decimal(0), 0
    for history in histories:
        if history.partial:
            return None
        for row in history.rows:
            if row.kind.casefold() != "authorize" or row.status.casefold() != "success":
                continue
            stamp = parse_time(row.date)
            if stamp is None:
                return None
            if (stamp.year, stamp.month) != (now.year, now.month) or stamp > now:
                continue
            if row.amount is None or row.amount < 0 or row.currency != "USD":
                return None
            total += row.amount
            count += 1
    return total, count


def _windows_proxy():
    # Only the Windows HTTPS setting applies. Never read process-wide proxy or CA overrides.
    registry = getattr(urllib.request, "getproxies_registry", None)
    if not registry:
        return None
    proxy = registry().get("https")
    if proxy and not urllib.request.proxy_bypass_registry("appapi.kripicard.com"):
        return proxy
    return None


class KripiCardClient:
    def __init__(self, key, *, transport=None, use_system_proxy=True):
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,512}", key):
            raise ProviderError("invalid_key")
        self._key = key
        suppress_http_diagnostics()
        try:
            proxy = _windows_proxy() if use_system_proxy and transport is None else None
            self._http = httpx.Client(
                follow_redirects=False, trust_env=False, verify=True, transport=transport, proxy=proxy,
                timeout=httpx.Timeout(8, connect=5),
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            )
        except (ValueError, httpx.InvalidURL, ImportError, OSError):
            raise ProviderError("network") from None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._http.close()

    def list_cards(self):
        rows = self._request("list").get("data")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ProviderError("response")
        cards = []
        seen = set()
        for row in rows:
            ident = _card_id(row.get("card_id"))
            if ident in seen:
                raise ProviderError("response")
            seen.add(ident)
            tail = _text(row.get("last4"), 4)
            expiry = _text(row.get("expiry"), 7)
            cards.append(CardSummary(ident, _safe_description(row.get("name_on_card"), self._key),
                                     tail if re.fullmatch(r"[0-9]{4}", tail) else "",
                                     _safe_description(row.get("status"), self._key), _balance(row),
                                     _safe_description(row.get("created_at"), self._key),
                                     expiry if EXPIRY.fullmatch(expiry) else "",
                                     _safe_description(row.get("card_brand"), self._key),
                                     _safe_description(row.get("card_type"), self._key)))
        return tuple(cards)

    def get_card(self, card, *, reveal=False):
        row = self._request("carddetails", _card_id(card.card_id))
        if row.get("card_id") not in (None, card.card_id):
            raise ProviderError("response")
        expiry = _text(row.get("expiry"), 7)
        pending = row.get("secrets_pending") is True
        secrets = CardSecrets()
        if reveal and not pending:
            number = _text(row.get("card_number"), 19)
            cvv = _text(row.get("cvv"), 4)
            if PAN.fullmatch(number) and card.last4 and not number.endswith(card.last4):
                raise ProviderError("response")
            secrets = CardSecrets(number if PAN.fullmatch(number) else "",
                                  cvv if re.fullmatch(r"[0-9]{3,4}", cvv) else "")
        return CardDetails(expiry if EXPIRY.fullmatch(expiry) else "",
                           _safe_description(row.get("status"), self._key), _balance(row), pending, secrets)

    def transactions(self, card):
        data = self._request("transactions", _card_id(card.card_id)).get("data")
        if (not isinstance(data, dict) or data.get("card_id") not in (None, card.card_id)
                or not isinstance(data.get("transactions"), list)
                or not all(isinstance(row, dict) for row in data["transactions"])):
            raise ProviderError("response")
        rows = []
        for row in data["transactions"]:
            kind = _safe_description(row.get("type"), self._key)
            currency = _text(row.get("currency"), 3)
            # KripiCard places the verification message in the merchant field.
            # Keep the displayed code out of diagnostic reprs and reason metadata.
            otp = kind.casefold() == "otp"
            if otp:
                is_verification = (row.get("reason") == "Card verification"
                                   or row.get("reason_code") == "verification")
                reason = "Card verification" if is_verification else ""
                reason_code = ""
            else:
                reason = _safe_description(row.get("reason"), self._key)
                reason_code = _safe_description(row.get("reason_code"), self._key)
            rows.append(Transaction(
                _safe_description(row.get("date"), self._key), kind,
                _safe_description(row.get("merchant"), self._key), _money(row.get("amount")),
                currency if CURRENCY.fullmatch(currency) else "",
                _safe_description(row.get("status"), self._key),
                reason, reason_code,
            ))
        total = data.get("total_transactions")
        return TransactionHistory(tuple(rows), _balance(data),
                                  data.get("transactions_partial") is True or type(total) is int and total > len(rows))

    def _request(self, operation, card_id=None):
        if operation not in {"list", "carddetails", "transactions"}:
            raise ProviderError("operation")
        request = {"api_key": self._key}
        if card_id is not None:
            request["card_id"] = card_id
        try:
            return self._read(operation, request)
        except httpx.TimeoutException:
            pass
        # Only the three read operations above may be repeated. Keep the same route.
        try:
            return self._read(operation, request)
        except httpx.ConnectTimeout:
            raise ProviderError("connect_timeout") from None
        except httpx.ReadTimeout:
            raise ProviderError("read_timeout") from None
        except httpx.TimeoutException:
            raise ProviderError("timeout") from None

    def _read(self, operation, request):
        try:
            deadline = monotonic() + 12
            with self._http.stream("POST", f"{API_ROOT}/{operation}", json=request) as response:
                if response.is_redirect:
                    raise ProviderError("redirect")
                if response.status_code in (401, 403):
                    raise ProviderError("auth")
                if response.status_code == 429:
                    raise ProviderError("rate")
                if response.status_code != 200:
                    raise ProviderError("http", response.status_code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProviderError("response")
                buffer = bytearray()
                for chunk in response.iter_bytes():
                    if monotonic() > deadline:
                        raise httpx.ReadTimeout("response deadline")
                    if len(buffer) + len(chunk) > MAX_RESPONSE:
                        raise ProviderError("response")
                    buffer.extend(chunk)
                result = json.loads(buffer, parse_float=Decimal)
                if not isinstance(result, dict) or result.get("success") is not True:
                    raise ProviderError("rejected")
                return result
        except httpx.TimeoutException:
            raise
        except (httpx.HTTPError, httpx.InvalidURL):
            raise ProviderError("network") from None
        except (ValueError, RecursionError):
            raise ProviderError("response") from None
