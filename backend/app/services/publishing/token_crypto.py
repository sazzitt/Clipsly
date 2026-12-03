"""Authenticated symmetric encryption and log redaction for local OAuth tokens.

Uses Python standard-library cryptographic primitives (HMAC-SHA256 + SHA256-CTR
with domain-separated subkeys and Encrypt-then-MAC integrity verification) so
OAuth refresh/access tokens stay encrypted at rest in SQLite with zero fragile
native package dependencies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path
from typing import Iterable, Optional

from backend.app.core.config import settings

_VERSION_PREFIX = "v1:"
_NONCE_SIZE = 16
_MAC_SIZE = 32
_KEY_FILENAME = ".oauth_master_key"

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/=]{8,}", re.IGNORECASE)
_QUERY_SECRET_PATTERN = re.compile(
    r"((?:access_token|refresh_token|client_secret|code|token)=)([^&\s'\"]+)",
    re.IGNORECASE,
)
_KNOWN_TOKEN_PREFIX_PATTERN = re.compile(
    r"\b(?:ya29\.[A-Za-z0-9._\-]{10,}|1//[A-Za-z0-9._\-]{10,}|IGQV[A-Za-z0-9._\-]{10,}|EAAG[A-Za-z0-9._\-]{10,})\b"
)


def _derive_subkeys(master_key: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master_key, b"clipsly-oauth-enc-v1", hashlib.sha256).digest()
    mac_key = hmac.new(master_key, b"clipsly-oauth-mac-v1", hashlib.sha256).digest()
    return enc_key, mac_key


def _get_or_create_master_key() -> bytes:
    env_override = getattr(settings, "OAUTH_ENCRYPTION_KEY", None) or os.environ.get("CLIPSLY_OAUTH_ENCRYPTION_KEY")
    if env_override and str(env_override).strip():
        return hashlib.sha256(str(env_override).strip().encode("utf-8")).digest()

    data_dir: Path = settings.DATA_DIR
    data_dir.mkdir(parents=True, exist_ok=True)
    key_file = data_dir / _KEY_FILENAME
    if key_file.exists():
        raw = key_file.read_bytes().strip()
        if raw:
            try:
                decoded = base64.urlsafe_b64decode(raw)
                if len(decoded) >= 32:
                    return hashlib.sha256(decoded).digest()
            except Exception:
                return hashlib.sha256(raw).digest()

    fresh_bytes = secrets.token_bytes(32)
    encoded = base64.urlsafe_b64encode(fresh_bytes)
    key_file.write_bytes(encoded)
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        # Windows ACLs differ from POSIX permissions; non-fatal.
        pass
    return hashlib.sha256(fresh_bytes).digest()


def _ctr_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_secret(plaintext: Optional[str]) -> Optional[str]:
    """Encrypts a sensitive token into an authenticated v1 ciphertext envelope."""
    if plaintext is None:
        return None
    text = str(plaintext)
    if not text:
        return ""

    master = _get_or_create_master_key()
    enc_key, mac_key = _derive_subkeys(master)

    nonce = secrets.token_bytes(_NONCE_SIZE)
    raw = text.encode("utf-8")
    stream = _ctr_keystream(enc_key, nonce, len(raw))
    ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    payload = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return f"{_VERSION_PREFIX}{payload}"


def decrypt_secret(token: Optional[str]) -> Optional[str]:
    """Decrypts and verifies an encrypted secret created by encrypt_secret."""
    if token is None:
        return None
    if token == "":
        return ""
    if not token.startswith(_VERSION_PREFIX):
        raise ValueError("Unsupported encrypted token envelope format.")

    raw_payload = base64.urlsafe_b64decode(token[len(_VERSION_PREFIX) :].encode("ascii"))
    if len(raw_payload) < _NONCE_SIZE + _MAC_SIZE:
        raise ValueError("Corrupted encrypted token payload.")

    nonce = raw_payload[:_NONCE_SIZE]
    tag = raw_payload[-_MAC_SIZE:]
    ciphertext = raw_payload[_NONCE_SIZE:-_MAC_SIZE]

    master = _get_or_create_master_key()
    enc_key, mac_key = _derive_subkeys(master)
    expected_tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Token MAC verification failed (tampered or wrong encryption key).")

    stream = _ctr_keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    return plaintext.decode("utf-8")


def redact_secrets(text: Optional[str], extra_secrets: Iterable[Optional[str]] = ()) -> str:
    """Strips bearer tokens, query parameters, and known secret strings before logging."""
    if not text:
        return ""
    sanitized = str(text)
    for secret in extra_secrets:
        if secret and len(str(secret)) >= 6:
            sanitized = sanitized.replace(str(secret), "[REDACTED]")
    sanitized = _BEARER_PATTERN.sub(r"\1[REDACTED]", sanitized)
    sanitized = _QUERY_SECRET_PATTERN.sub(r"\1[REDACTED]", sanitized)
    sanitized = _KNOWN_TOKEN_PREFIX_PATTERN.sub("[REDACTED]", sanitized)
    return sanitized
