from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.crypto import IV, PRESET_KEY, RSA_EXPONENT, RSA_MODULUS, generate_secret_key, weapi_encrypt


def _aes_cbc_decrypt_b64(b64_data: str, key: bytes) -> bytes:
    raw = base64.b64decode(b64_data)
    cipher = Cipher(algorithms.AES(key), modes.CBC(IV))
    decryptor = cipher.decryptor()
    padded = decryptor.update(raw) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


class TestWeapiCrypto(unittest.TestCase):
    def test_encrypt_roundtrip_and_rsa_format(self) -> None:
        payload = {"taskId": "t1", "workId": "w2", "score": 4, "comment": "不错"}
        secret_key = "0123456789abcdef"

        encrypted = weapi_encrypt(payload, secret_key=secret_key)
        self.assertEqual(set(encrypted.keys()), {"params", "encSecKey"})

        enc_sec_key = encrypted["encSecKey"]
        self.assertEqual(len(enc_sec_key), 256)
        self.assertEqual(enc_sec_key, enc_sec_key.lower())
        expected_rsa = format(
            pow(int.from_bytes(secret_key[::-1].encode("utf-8"), "big"), RSA_EXPONENT, RSA_MODULUS),
            "0256x",
        )
        self.assertEqual(enc_sec_key, expected_rsa)

        # Decrypt second pass with secret_key, then first pass with PRESET_KEY
        first_b64 = _aes_cbc_decrypt_b64(encrypted["params"], secret_key.encode("utf-8")).decode("ascii")
        plaintext = _aes_cbc_decrypt_b64(first_b64, PRESET_KEY).decode("utf-8")
        self.assertEqual(json.loads(plaintext), payload)

    def test_deterministic_with_fixed_key(self) -> None:
        payload = {"a": 1}
        self.assertEqual(
            weapi_encrypt(payload, secret_key="abcdefghijklmnop"),
            weapi_encrypt(payload, secret_key="abcdefghijklmnop"),
        )

    def test_invalid_key_length_raises(self) -> None:
        with self.assertRaises(ValueError):
            weapi_encrypt({"a": 1}, secret_key="short")

    def test_generate_secret_key_length(self) -> None:
        key = generate_secret_key(16)
        self.assertEqual(len(key), 16)
        self.assertTrue(key.isalnum())


if __name__ == "__main__":
    unittest.main()
