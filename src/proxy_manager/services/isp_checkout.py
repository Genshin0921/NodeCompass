"""Guard a paid ISP order against repeated submissions after an uncertain result."""
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
import json
from os import fsync, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from proxy_manager.provider.errors import ProviderError
from proxy_manager.provider.isp_purchase import ISPOrder, ISPPurchaseClient, OrderReceipt
from proxy_manager.security.dpapi import PasswordProtectionError, protect_password, unprotect_password


@dataclass(frozen=True)
class SavedISPOrder:
    country: str
    period: str
    target: str
    coupon: str = field(repr=False)


@dataclass(frozen=True)
class CompletedPurchase:
    receipt: OrderReceipt
    remembered: bool


class PendingOrder:
    def _mark_pending(self):
        try:
            with self.pending.open("xb") as stream:
                stream.write((datetime.now(UTC).isoformat() + "\n").encode("ascii"))
                stream.flush()
                fsync(stream.fileno())
        except FileExistsError:
            raise ProviderError("order_pending") from None
        except OSError:
            raise ProviderError("order_local") from None

    def clear_pending(self):
        try:
            self.pending.unlink(missing_ok=True)
        except OSError:
            raise ProviderError("order_pending") from None


class ISPCheckout(PendingOrder):
    def __init__(self, directory, credential, *, client_factory=ISPPurchaseClient):
        self.pending = directory / "isp-purchase-pending"
        profile = sha256(credential.profile_id.encode("utf-8")).hexdigest()
        self.preferences = directory / f"last-isp-order-{profile}.dpapi"
        self.credential = credential
        self.client_factory = client_factory

    def catalog(self):
        with self.client_factory(self.credential.key) as client:
            return client.catalog()

    def last_order(self):
        try:
            with self.preferences.open("rb") as stream:
                encrypted = stream.read(16385)
            if len(encrypted) > 16384:
                return None
            values = json.loads(unprotect_password(encrypted))
            if not isinstance(values, dict) or set(values) != {"country", "period", "target", "coupon"}:
                return None
            if not all(isinstance(value, str) for value in values.values()):
                return None
            ISPOrder(quantity=1, **values).payload()
            return SavedISPOrder(**values)
        except (OSError, ValueError, RecursionError, PasswordProtectionError, ProviderError):
            return None

    def _remember(self, order):
        temporary = None
        try:
            content = json.dumps({"country": order.country, "period": order.period,
                                  "target": order.target, "coupon": order.coupon})
            encrypted = protect_password(content)
            with NamedTemporaryFile(dir=self.preferences.parent, prefix="isp-order-", suffix=".tmp",
                                    delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(encrypted)
                stream.flush()
                fsync(stream.fileno())
            replace(temporary, self.preferences)
            return True
        except (OSError, PasswordProtectionError):
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def quote(self, order):
        with self.client_factory(self.credential.key) as client:
            return client.quote(order)

    def checkout(self, order, approved):
        if self.pending.exists():
            raise ProviderError("order_pending")
        with self.client_factory(self.credential.key) as client:
            fresh = client.quote(order)
            if (fresh.total, fresh.currency, fresh.coupon_savings, fresh.warning) != (
                approved.total, approved.currency, approved.coupon_savings, approved.warning,
            ):
                raise ProviderError("quote_changed")
            if fresh.balance < fresh.total:
                raise ProviderError("insufficient_balance")
            self._mark_pending()
            try:
                receipt = client.submit(order)
            except ProviderError as error:
                if error.kind != "order_unknown":
                    self.clear_pending()
                raise
            if receipt.total != approved.total:
                raise ProviderError("receipt_mismatch")
            self.clear_pending()
            return CompletedPurchase(receipt, self._remember(order))
