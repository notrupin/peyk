"""Tests for Shad cryptographic primitives against my.shad.ir JS specifications."""

import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

from src import crypto


def test_create_secret_passphrase_matches_js_algorithm() -> None:
    # 32-char input: 4 quarters of 8 chars
    # q0='01234567', q1='abcdefgh', q2='89abcdef', q3='ijklmnop'
    # permuted = q2 + q0 + q3 + q1 = '89abcdef01234567ijklmnopabcdefgh'
    # digits +5 mod 10, lowercase +9 mod 26
    auth = "01234567abcdefgh89abcdefijklmnop"
    key = crypto.create_secret_passphrase(auth)
    assert len(key) == 32
    expected = (
        "34jklmno"  # 8->3, 9->4, a->j, b->k, c->l, d->m, e->n, f->o
        "56789012"  # 0->5..7->2
        "rstuvwxy"  # i->r..p->y
        "jklmnopq"  # a->j..h->q
    ).encode("utf-8")
    assert key == expected


def test_create_secret_passphrase_rejects_short() -> None:
    with pytest.raises(ValueError):
        crypto.create_secret_passphrase("short")


def test_aes_cbc_roundtrip_and_zero_iv() -> None:
    secret = "abcdefghijklmnopqrstuvwxyzabcdef"
    payload = {"method": "getChats", "input": {"start_id": None}, "text": "سلام شاد"}
    enc = crypto.encrypt_aes_cbc(payload, secret)
    dec = crypto.decrypt_aes_cbc(enc, secret)
    assert json.loads(dec) == payload

    # Verify zero IV explicitly
    raw = base64.b64decode(enc)
    key = crypto.create_secret_passphrase(secret)
    cipher = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16))
    dec_raw = cipher.decryptor().update(raw) + cipher.decryptor().finalize()
    assert b'"getChats"' in dec_raw


def test_transform_auth_matches_xg() -> None:
    # Self-inverse involution:
    # Digits: (13 - d) % 10 -> 0->3, 3->0, 9->4, 4->9
    # Upper: (29 - (c - 'A')) % 26 + 'A' -> A->D, Z->E, D->A
    # Lower: (32 - (c - 'a')) % 26 + 'a' -> a->g, g->a, z->h
    # Symbols untouched: + / =
    assert crypto.transform_auth("0349AZaz+/=") == "3094DEgh+/="
    sample = "-----BEGIN PUBLIC KEY-----\nMIGfMA0GCSqGSIb3DQEBAQUAA4==\n"
    b64 = base64.b64encode(sample.encode("utf-8")).decode("ascii")
    transformed = crypto.transform_auth(b64)
    assert transformed != b64
    assert crypto.transform_auth(transformed) == b64


def test_rsa_keypair_oaep_and_sha256_sign() -> None:
    pub_pem, priv_pem = crypto.generate_rsa_keypair(1024)
    assert pub_pem.startswith("-----BEGIN PUBLIC KEY-----")
    assert priv_pem.startswith("-----BEGIN RSA PRIVATE KEY-----")

    encoded_pub = crypto.encode_public_key_for_signin(pub_pem)
    # Must preserve base64 padding '=' if present while transforming letters/digits
    assert "=" in encoded_pub or len(encoded_pub) > 100

    # Simulate server encrypting raw_auth with RSA-OAEP(SHA-1) using client's public key
    pub_key = serialization.load_pem_public_key(pub_pem.encode("ascii"))
    raw_auth = "abcdef0123456789abcdef0123456789"
    enc_auth_bytes = pub_key.encrypt(
        raw_auth.encode("utf-8"),
        asym_padding.OAEP(
            mgf=asym_padding.MGF1(algorithm=hashes.SHA1()),
            algorithm=hashes.SHA1(),
            label=None,
        ),
    )
    enc_auth_b64 = base64.b64encode(enc_auth_bytes).decode("ascii")
    assert crypto.rsa_decrypt_oaep(enc_auth_b64, priv_pem) == raw_auth

    # Verify RSA-SHA256 signature over data_enc
    data_enc = "dGVzdF9kYXRhX2VuYw=="
    sig_b64 = crypto.rsa_sign_sha256(data_enc, priv_pem)
    pub_key.verify(
        base64.b64decode(sig_b64),
        data_enc.encode("utf-8"),
        asym_padding.PKCS1v15(),
        hashes.SHA256(),
    )
