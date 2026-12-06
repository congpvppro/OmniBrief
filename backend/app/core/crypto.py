"""Authenticated symmetric encryption helper for scraper cookies and credentials (`ING-04`)."""

from __future__ import annotations

import base64
import json

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_KEY_SALT = b"omnibrief-credential-salt-v1"
_KEY_INFO = b"omnibrief-scraper-credentials-v1"
_TOKEN_PREFIX = "v1:"


class CredentialDecryptionError(Exception):
    """Raised when encrypted scraper credentials cannot be decrypted or verified."""


def _derive_fernet_key(master_secret: str) -> bytes:
    if not master_secret:
        raise ValueError("Master secret for SecretBox must not be empty.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_KEY_SALT,
        info=_KEY_INFO,
    )
    derived = hkdf.derive(master_secret.encode("utf-8"))
    return base64.urlsafe_b64encode(derived)


class SecretBox:
    """Fernet authenticated encryption box keyed via HKDF-SHA256."""

    def __init__(self, master_secret: str) -> None:
        self._fernet = Fernet(_derive_fernet_key(master_secret))

    def encrypt_json(self, payload: dict[str, object]) -> str:
        """Serialize and encrypt a JSON object, returning a versioned ciphertext token."""
        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        token = self._fernet.encrypt(serialized).decode("ascii")
        return f"{_TOKEN_PREFIX}{token}"

    def decrypt_json(self, ciphertext: str) -> dict[str, object]:
        """Verify and decrypt a versioned ciphertext token back into a JSON dictionary."""
        if not ciphertext.startswith(_TOKEN_PREFIX):
            raise CredentialDecryptionError("Unsupported credential ciphertext version.")
        raw_token = ciphertext[len(_TOKEN_PREFIX) :].encode("ascii")
        try:
            plaintext = self._fernet.decrypt(raw_token)
            decoded = json.loads(plaintext.decode("utf-8"))
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise CredentialDecryptionError(
                "Stored scraper credentials could not be decrypted."
            ) from exc
        if not isinstance(decoded, dict):
            raise CredentialDecryptionError("Stored scraper credential payload must be an object.")
        return decoded
