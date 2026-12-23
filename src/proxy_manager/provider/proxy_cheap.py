from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime
from hashlib import sha256
from ipaddress import IPv4Address
import re

from .errors import ProviderError
from .schemas import ProxyItem, _port, _text

import httpx


@dataclass(frozen=True, repr=False)
class ProxyCheapKeys:
    key: str
    secret: str

    def __post_init__(self):
        for value in (self.key, self.secret):
            if not isinstance(value, str) or not value or not value.isascii() or not value.isprintable() or " " in value:
                raise ValueError("invalid_credentials")

    @property
    def profile_id(self):
        return "cheap:" + sha256(self.key.encode("ascii")).hexdigest()


SERVICE = "static-residential-ipv4"
ROOT = "https://api.proxy-cheap.com"
ORDER = "/v2/order/" + SERVICE
ROUTES = {
    "balance": ("GET", "/account/balance"),
    "list": ("GET", "/proxies"),
    "plans": ("GET", "/v2/order"),
    "options": ("POST", ORDER),
    "price": ("POST", ORDER + "/price"),
    "execute": ("POST", ORDER + "/execute"),
}


CUSTOM_PROFILE = "local:custom"


def supplier(profile_id):
    if profile_id == CUSTOM_PROFILE:
        return "自定义代理"
    return "Proxy-Cheap" if (profile_id or "").startswith("cheap:") else "Proxy-Seller"


def amount(value):
    try:
        result = Decimal(str(value))
        if result.is_finite() and result >= 0 and result.adjusted() < 15 and result.as_tuple().exponent >= -12:
            return result
    except (InvalidOperation, ValueError):
        pass
    raise ProviderError("response")


class CheapClient:
    def __init__(self, keys, *, transport=None):
        self.keys = keys
        self.transport = transport

    def _request(self, operation, payload=None):
        method, path = ROUTES[operation]
        try:
            with httpx.Client(transport=self.transport, follow_redirects=False, verify=True,
                              trust_env=False, timeout=httpx.Timeout(15, connect=5)) as client:
                response = client.request(method, ROOT + path, json=payload, headers={
                    "X-Api-Key": self.keys.key, "X-Api-Secret": self.keys.secret,
                })
            if response.status_code in (401, 403):
                raise ProviderError("auth")
            if response.status_code == 429:
                raise ProviderError("rate")
            if response.is_redirect:
                raise ProviderError("redirect")
            if response.status_code != 200:
                raise ProviderError("order_rejected" if response.status_code == 422 else "http")
            body = response.json(parse_float=Decimal)
            if isinstance(body, dict):
                if isinstance(body.get("errors"), dict) and body["errors"].get("couponCode"):
                    raise ProviderError("coupon_rejected")
                if body.get("error") or body.get("errors") or body.get("success") is False:
                    raise ProviderError("order_rejected")
                # GET /proxies also returns an envelope. Do not accept a partial
                # page as a complete replacement for the stored inventory.
                if operation == "list" and set(body) in ({"proxies"}, {"proxies", "success"}):
                    if body.get("success", True) is True:
                        body = body["proxies"]
            if isinstance(body, list if operation == "list" else dict):
                return body
        except httpx.TimeoutException:
            raise ProviderError("timeout") from None
        except httpx.HTTPError:
            raise ProviderError("network") from None
        except (ValueError, InvalidOperation, RecursionError):
            pass
        raise ProviderError("response")

    def balance(self):
        return amount(self._request("balance").get("balance"))

    def proxies(self):
        rows = []
        for entry in self._request("list"):
            if not isinstance(entry, dict) or not isinstance(entry.get("networkType"), str) or not entry["networkType"]:
                raise ProviderError("response")
            if entry["networkType"] == "RESIDENTIAL_STATIC":
                rows.append(_proxy(entry))
        if len({r.provider_id for r in rows}) != len(rows):
            raise ProviderError("duplicate_proxy_id")
        return rows

    def plans(self):
        services = self._request("plans").get("services")
        if isinstance(services, list):
            for service in services:
                if isinstance(service, dict) and service.get("id") == SERVICE:
                    return choices(service.get("plans"))
        raise ProviderError("response")

    def options(self, plan):
        data = self._request("options", {"planId": plan})
        if data.get("serviceId") != SERVICE:
            raise ProviderError("response")
        countries = data.get("countries")
        periods = data.get("periods")
        if not isinstance(countries, list) or not countries or not all(
                isinstance(c, str) and re.fullmatch("[A-Z]{2}", c) for c in countries):
            raise ProviderError("response")
        if not isinstance(periods, dict) or not periods or not all(
                isinstance(values, list) and values and all(type(v) is int and v > 0 for v in values)
                for values in periods.values()):
            raise ProviderError("response")
        for key in ("regions", "cities", "isps"):
            catalog = data.get(key) or {}
            if not isinstance(catalog, dict):
                raise ProviderError("response")
            for items in catalog.values():
                if items:
                    choices(items)
                    if any(not isinstance(item.get("isps", []), list) for item in items):
                        raise ProviderError("response")
            data[key] = catalog
        return data


def choices(items):
    if not isinstance(items, list) or not items or not all(
            isinstance(item, dict) and all(isinstance(item.get(k), str) and item[k] for k in ("id", "label"))
            for item in items):
        raise ProviderError("response")
    return items


def _proxy(data):
    conn, auth = data.get("connection"), data.get("authentication") or {}
    ident = data.get("id")
    if (not isinstance(conn, dict) or not isinstance(auth, dict) or
            not re.fullmatch(r"[0-9]{1,20}", str(ident)) or not _text(data, "status")):
        raise ProviderError("response")
    address = _text(conn, "connectIp") or _text(conn, "publicIp")
    expiry = _text(data, "expiresAt")
    try:
        if address and re.fullmatch(r"(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}", address):
            host = address
        else:
            host = str(IPv4Address(address))
        expires = datetime.fromisoformat(expiry).date() if expiry else None
    except (ValueError, TypeError):
        raise ProviderError("response") from None
    http, socks = _port(conn, "httpPort"), _port(conn, "socks5Port")
    username, password = _text(auth, "username"), _text(auth, "password")
    status = data["status"].lower()
    if bool(username) != bool(password) or (status == "active" and not (http or socks)):
        raise ProviderError("response")
    return ProxyItem(str(ident), host, http, socks, username, password, _text(data, "countryCode"),
                     status, None, expires)


def check_connection(keys: ProxyCheapKeys, *, transport=None):
    try:
        CheapClient(keys, transport=transport).balance()
        return "ok"
    except ProviderError as error:
        return "response" if error.kind == "order_rejected" else error.kind
