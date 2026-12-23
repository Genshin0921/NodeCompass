"""Per-panel, DPAPI-protected metadata. Never persist panel responses."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from proxy_manager.security.dpapi import protect_password, unprotect_password
from .panel_geo import Finding, Result
from .geoip import normalize_ip, public_ip

CACHE_TTL = 86400
VERIFY_TTL = 600


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class RouteCache:
    def __init__(self, directory, credentials, pin, publish, *, force=False):
        self.path = Path(directory) / "panel-route-cache.dpapi"
        self.scope = digest([credentials.base_url, pin.endpoint.host, pin.endpoint.port, pin.algorithm, pin.sha256])
        self.publish = publish
        self.force = force
        self.records = {}
        try:
            if self.path.stat().st_size > 512 * 1024:
                return
            payload = json.loads(unprotect_password(self.path.read_bytes()))
            if payload["scope"] == self.scope and isinstance(payload["rows"], dict):
                self.records = payload["rows"]
        except Exception:
            # A damaged or foreign cache must not block live reads.
            pass

    def lookup(self, ident, name, signature=None):
        row = self.records.get(digest([ident, name]))
        try:
            if not row or not 0 <= time() - row["stamp"] < CACHE_TTL:
                return None
            if signature is not None and (self.force or signature != row["signature"]
                                          or time() - row["stamp"] >= VERIFY_TTL):
                return None
            if not public_ip(normalize_ip(row["ip"])):
                return None
            return Finding("located", row["ip"], row["conditional"], source="cache",
                           checked=row["stamp"], protocol=row["protocol"], port=row["port"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def preview(self, rows):
        users = {r.record_id: r.name for r in rows}
        if None in users or len(users) != len(rows):
            return
        hits = {i: self.lookup(i, name) or Finding("pending") for i, name in users.items()}
        if any(row.ip for row in hits.values()):
            self.publish(Result("ok", hits, users))

    def signature(self, before, user, inbound, expected, outbound):
        # Changes to unrelated users must not invalidate this association.
        applicable = [r for r in before["rules"] if not r.get("user") or user in r["user"]
                      or any(v.startswith(("regex:", "regexp:")) for v in r["user"])]
        return digest(["panel-v1", before["process"], before["started_from_file"], inbound, applicable, expected,
                       outbound.protocol, outbound.servers])

    def commit(self, result, signatures):
        if result.status != "ok":
            if result.status == "changed" or result.diagnostic in {"ssh_host_key_changed", "auth", "path", "redirect"}:
                self.write({})
            return result
        rows, saved = {}, {}
        for i, finding in result.rows.items():
            if i in signatures and finding.ip and finding.source in ("verified", "cache"):
                if finding.source == "verified":
                    finding = replace(finding, checked=time())
                saved[digest([i, result.users[i]])] = dict(
                    ip=finding.ip, stamp=finding.checked, conditional=finding.conditional,
                    protocol=finding.protocol, port=finding.port, signature=signatures[i])
            elif i in signatures and finding.source == "config":
                key = digest([i, result.users[i]])
                previous = self.records.get(key)
                if isinstance(previous, dict) and previous.get("signature") == signatures[i]:
                    saved[key] = previous
            rows[i] = finding
        self.write(saved)
        return replace(result, rows=rows)

    def write(self, rows):
        temp = None
        try:
            blob = protect_password(json.dumps({"scope": self.scope, "rows": rows}))
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                temp = Path(f.name)
                f.write(blob)
            temp.replace(self.path)
            self.records = rows
        except Exception:
            if temp:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
