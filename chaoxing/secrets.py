# -*- coding: utf-8 -*-
"""Cross-platform credential stores.

Desktop builds prefer the operating-system credential manager via ``keyring``.
Headless Linux can use an Argon2id-derived AES-GCM encrypted JSON file.
"""

import base64
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional


SERVICE_NAME = "ChaoxingAssistant"


class CredentialError(Exception):
    pass


class CredentialStore:
    def get(self, account_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def set(self, account_id: str, value: Dict[str, Any]) -> None:
        raise NotImplementedError

    def delete(self, account_id: str) -> None:
        raise NotImplementedError


class KeyringCredentialStore(CredentialStore):
    def __init__(self, service_name: str = SERVICE_NAME):
        try:
            import keyring
        except ImportError:
            raise CredentialError("keyring is not installed")
        self.keyring = keyring
        self.service_name = service_name

    def get(self, account_id: str) -> Optional[Dict[str, Any]]:
        try:
            payload = self.keyring.get_password(self.service_name, account_id)
        except Exception as exc:
            raise CredentialError("system credential lookup failed: %s" % exc)
        if not payload:
            return None
        try:
            value = json.loads(payload)
        except ValueError:
            raise CredentialError("stored credential payload is invalid")
        return value if isinstance(value, dict) else None

    def set(self, account_id: str, value: Dict[str, Any]) -> None:
        try:
            self.keyring.set_password(
                self.service_name, account_id,
                json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        except Exception as exc:
            raise CredentialError("system credential write failed: %s" % exc)

    def delete(self, account_id: str) -> None:
        try:
            self.keyring.delete_password(self.service_name, account_id)
        except Exception as exc:
            # Missing credentials are already deleted; backends use different
            # exception classes, so normalize based on the message.
            if "not found" not in str(exc).lower():
                raise CredentialError("system credential delete failed: %s" % exc)


class EncryptedFileCredentialStore(CredentialStore):
    FORMAT_VERSION = 1

    def __init__(self, path: Path, master_password: str):
        if not master_password:
            raise CredentialError("master password is required")
        try:
            from argon2.low_level import Type, hash_secret_raw
            from Crypto.Cipher import AES
        except ImportError:
            raise CredentialError("argon2-cffi and pycryptodome are required")
        self.path = Path(path)
        self.master_password = master_password.encode("utf-8")
        self._argon_type = Type
        self._hash_secret_raw = hash_secret_raw
        self._aes = AES

    def get(self, account_id: str) -> Optional[Dict[str, Any]]:
        return self._read_all().get(account_id)

    def set(self, account_id: str, value: Dict[str, Any]) -> None:
        data = self._read_all()
        data[account_id] = value
        self._write_all(data)

    def delete(self, account_id: str) -> None:
        data = self._read_all()
        if account_id in data:
            del data[account_id]
            self._write_all(data)

    def _derive_key(self, salt: bytes) -> bytes:
        return self._hash_secret_raw(
            secret=self.master_password, salt=salt,
            time_cost=3, memory_cost=65536, parallelism=2,
            hash_len=32, type=self._argon_type.ID,
        )

    def _read_all(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
            salt = base64.b64decode(envelope["salt"])
            nonce = base64.b64decode(envelope["nonce"])
            ciphertext = base64.b64decode(envelope["ciphertext"])
            tag = base64.b64decode(envelope["tag"])
            cipher = self._aes.new(self._derive_key(salt), self._aes.MODE_GCM,
                                   nonce=nonce)
            plaintext = cipher.decrypt_and_verify(ciphertext, tag)
            data = json.loads(plaintext.decode("utf-8"))
        except Exception as exc:
            raise CredentialError("encrypted credential file cannot be opened: %s" % exc)
        return data if isinstance(data, dict) else {}

    def _write_all(self, data: Dict[str, Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        salt, nonce = os.urandom(16), os.urandom(12)
        cipher = self._aes.new(self._derive_key(salt), self._aes.MODE_GCM,
                               nonce=nonce)
        plaintext = json.dumps(data, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8")
        ciphertext, tag = cipher.encrypt_and_digest(plaintext)
        envelope = {
            "version": self.FORMAT_VERSION,
            "kdf": "argon2id",
            "cipher": "aes-256-gcm",
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
            "tag": base64.b64encode(tag).decode("ascii"),
        }
        fd, temp_name = tempfile.mkstemp(prefix=".secrets-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(envelope, handle, ensure_ascii=False,
                          separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, str(self.path))
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)


def build_credential_store(path: Path, master_password: str = "") -> CredentialStore:
    if master_password:
        return EncryptedFileCredentialStore(path, master_password)
    return KeyringCredentialStore()
