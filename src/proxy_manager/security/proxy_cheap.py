from base64 import b64decode, b64encode
import json

import pywintypes
import win32cred
from winerror import ERROR_NOT_FOUND

from proxy_manager.provider.proxy_cheap import ProxyCheapKeys
from .credentials import CredentialError
from .dpapi import PasswordProtectionError, protect_password, unprotect_password


class ProxyCheapStore:
    def __init__(self, target="ProxyManager/ProxyCheap/v1"):
        self.target = target

    def save(self, keys: ProxyCheapKeys):
        try:
            blob = b64encode(protect_password(json.dumps([keys.key, keys.secret]))).decode("ascii")
            if blob and len(blob) * 2 <= 2560:
                win32cred.CredWrite({
                    "TargetName": self.target, "Type": win32cred.CRED_TYPE_GENERIC,
                    "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE, "CredentialBlob": blob,
                }, 0)
                return
        except (PasswordProtectionError, pywintypes.error, ValueError):
            pass
        raise CredentialError("credential_write_failed")

    def load(self):
        try:
            record = win32cred.CredRead(self.target, win32cred.CRED_TYPE_GENERIC, 0)
            blob = b64decode(record["CredentialBlob"].decode("utf-16-le"), validate=True)
            data = json.loads(unprotect_password(blob))
            if isinstance(data, list) and len(data) == 2:
                return ProxyCheapKeys(*data)
        except pywintypes.error as error:
            if error.winerror == ERROR_NOT_FOUND:
                return None
        except (PasswordProtectionError, KeyError, AttributeError, ValueError, TypeError):
            pass
        raise CredentialError("credential_read_failed")

    def delete(self):
        try:
            win32cred.CredDelete(self.target, win32cred.CRED_TYPE_GENERIC, 0)
            return
        except pywintypes.error as error:
            if error.winerror == ERROR_NOT_FOUND:
                return
        raise CredentialError("credential_delete_failed")
