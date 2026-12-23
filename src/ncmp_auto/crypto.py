"""Pure-Python implementation of NetEase Cloud Music `weapi` encryption."""

from __future__ import annotations

import base64
import json
import secrets
import string
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PRESET_KEY = b"0CoJUm6Qyw8W8jud"
IV = b"0102030405060708"
RSA_EXPONENT = 0x010001
RSA_MODULUS = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725"
    "152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312"
    "ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424"
    "d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7",
    16,
)
_BASE62_ALPHABET = string.ascii_letters + string.digits


def generate_secret_key(length: int = 16) -> str:
    """Generate a random base62 key used as the second AES layer key."""
    return "".join(secrets.choice(_BASE62_ALPHABET) for _ in range(length))


def _aes_cbc_encrypt_b64(plaintext: bytes, key: bytes) -> bytes:
    """Encrypt bytes using AES-128-CBC with PKCS7 padding and return Base64 bytes."""
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(IV))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(ciphertext)


def _rsa_encrypt_hex(secret_key: str) -> str:
    """Apply NetEase's textbook RSA to the reversed secret key, formatted to 256 hex chars."""
    reversed_bytes = secret_key[::-1].encode("utf-8")
    message_int = int.from_bytes(reversed_bytes, byteorder="big")
    encrypted_int = pow(message_int, RSA_EXPONENT, RSA_MODULUS)
    return format(encrypted_int, "0256x")


def weapi_encrypt(payload: dict[str, Any], secret_key: str | None = None) -> dict[str, str]:
    """Encrypt a JSON payload dict into NetEase `weapi` form fields (`params`, `encSecKey`)."""
    key_str = secret_key if secret_key is not None else generate_secret_key(16)
    key_bytes = key_str.encode("utf-8")
    if len(key_bytes) != 16:
        raise ValueError("weapi secret_key must be exactly 16 UTF-8 bytes")

    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    first_pass = _aes_cbc_encrypt_b64(serialized, PRESET_KEY)
    second_pass = _aes_cbc_encrypt_b64(first_pass, key_bytes)
    enc_sec_key = _rsa_encrypt_hex(key_str)
    return {
        "params": second_pass.decode("ascii"),
        "encSecKey": enc_sec_key,
    }
