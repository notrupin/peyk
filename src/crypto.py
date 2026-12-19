"""Cryptographic primitives reverse-engineered from my.shad.ir messenger bundle."""

from __future__ import annotations

import base64
import json
import secrets
import string
from typing import Any

from cryptography.hazmat.primitives import hashes, padding as sym_padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ZERO_IV = b"\x00" * 16


def generate_tmp_session(length: int = 32) -> str:
    """Generate a random lowercase ASCII temporary session token (32 chars)."""
    alphabet = string.ascii_lowercase
    return "".join(secrets.choice(alphabet) for _ in range(length))


def create_secret_passphrase(auth: str) -> bytes:
    """Derive the 32-byte AES-256 key from a 32-char auth or tmp_session string.

    Matches `yd.createSecretPassphrase` in my.shad.ir's messenger bundle:
    - Permute 8-char slices: s[16:24] + s[0:8] + s[24:32] + s[8:16]
    - Shift digits by +5 mod 10, other chars relative to 'a' by +9 mod 26.
    """
    if not auth or len(auth) < 32:
        raise ValueError("auth/tmp_session must be at least 32 characters")

    s = auth[16:24] + auth[0:8] + auth[24:32] + auth[8:16]
    out: list[str] = []
    for ch in s:
        if "0" <= ch <= "9":
            out.append(chr(((ord(ch) - ord("0") + 5) % 10) + ord("0")))
        else:
            out.append(chr(((ord(ch) - ord("a") + 9) % 26) + ord("a")))
    return "".join(out).encode("utf-8")


def encrypt_aes_cbc(payload: Any, secret_token: str) -> str:
    """Encrypt a JSON-serializable object or string using Shad's AES-256-CBC scheme."""
    key = create_secret_passphrase(secret_token)
    if isinstance(payload, str):
        raw_text = payload
    else:
        raw_text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    raw_bytes = raw_text.encode("utf-8")

    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(raw_bytes) + padder.finalize()

    cipher = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV))
    encryptor = cipher.encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


def decrypt_aes_cbc(data_enc_b64: str, secret_token: str) -> str:
    """Decrypt Base64 AES-256-CBC payload using Shad's key derivation."""
    key = create_secret_passphrase(secret_token)
    ciphertext = base64.b64decode(data_enc_b64)

    cipher = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()

    unpadder = sym_padding.PKCS7(128).unpadder()
    plaintext = unpadder.update(padded) + unpadder.finalize()
    return plaintext.decode("utf-8")


def transform_auth(value: str) -> str:
    """Apply Shad API v6 self-inverse character substitution (`Xg` / `Ee`) to auth or base64 public key."""
    out: list[str] = []
    for ch in value:
        if "0" <= ch <= "9":
            out.append(chr(((13 - (ord(ch) - ord("0"))) % 10) + ord("0")))
        elif "A" <= ch <= "Z":
            out.append(chr(((29 - (ord(ch) - ord("A"))) % 26) + ord("A")))
        elif "a" <= ch <= "z":
            out.append(chr(((32 - (ord(ch) - ord("a"))) % 26) + ord("a")))
        else:
            out.append(ch)
    return "".join(out)


def generate_rsa_keypair(key_size: int = 1024) -> tuple[str, str]:
    """Generate an RSA keypair and return `(public_pem, private_pem)` strings."""
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=key_size,
    )
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii").rstrip("\n")
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii").rstrip("\n")
    return public_pem, private_pem


def encode_public_key_for_signin(public_pem: str) -> str:
    """Encode PEM public key as `transform_auth(base64(public_pem))` for `signIn`."""
    b64_pem = base64.b64encode(public_pem.encode("utf-8")).decode("ascii")
    return transform_auth(b64_pem)


def rsa_decrypt_oaep(ciphertext_b64: str, private_pem: str) -> str:
    """Decrypt Base64 RSA-OAEP (SHA-1) `auth` returned by `signIn`."""
    private_key = serialization.load_pem_private_key(
        private_pem.encode("ascii"),
        password=None,
    )
    ciphertext = base64.b64decode(ciphertext_b64)
    plaintext = private_key.decrypt(
        ciphertext,
        asym_padding.OAEP(
            mgf=asym_padding.MGF1(algorithm=hashes.SHA1()),
            algorithm=hashes.SHA1(),
            label=None,
        ),
    )
    return plaintext.decode("utf-8")


def rsa_sign_sha256(data_enc: str, private_pem: str) -> str:
    """Compute Base64 RSASSA-PKCS1-v1_5 SHA-256 signature over `data_enc`."""
    private_key = serialization.load_pem_private_key(
        private_pem.encode("ascii"),
        password=None,
    )
    signature = private_key.sign(
        data_enc.encode("utf-8"),
        asym_padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return base64.b64encode(signature).decode("ascii")
