"""Qadam MedStore: encrypted backup files for the backup folder (pure stdlib).

The folder is locked with the admin login password. A backup file is:
    MAGIC (8 bytes) | salt (16) | nonce (16) | ciphertext | tag (32)
- key = PBKDF2-HMAC-SHA256(admin password, salt), split into an encryption key and a MAC key
- keystream = SHAKE-256(enc_key || nonce), XOR with the SQLite file bytes
- tag = HMAC-SHA256(mac_key, header || ciphertext), checked before anything is decrypted,
  so a wrong password or a changed file is refused instead of restoring garbage.
"""
import hashlib
import hmac
import os

MAGIC = b"MSBKENC1"
ITER = 150000
_HEAD = len(MAGIC) + 16 + 16


def derive_master(password, salt):
    return hashlib.pbkdf2_hmac("sha256", str(password or "").encode("utf-8"), bytes(salt), ITER, dklen=32)


def _keys(master):
    return hmac.new(master, b"enc", hashlib.sha256).digest(), hmac.new(master, b"mac", hashlib.sha256).digest()


def _xor(data, enc_key, nonce):
    if not data:
        return b""
    ks = hashlib.shake_256(enc_key + nonce).digest(len(data))
    return (int.from_bytes(data, "big") ^ int.from_bytes(ks, "big")).to_bytes(len(data), "big")


def is_encrypted(blob):
    return bytes(blob[:len(MAGIC)]) == MAGIC


def encrypt_with_master(plain, master, salt):
    """Encrypts with a master key already derived from the password and this salt (used by the running server)."""
    nonce = os.urandom(16)
    ek, mk = _keys(master)
    head = MAGIC + bytes(salt) + nonce
    ct = _xor(bytes(plain), ek, nonce)
    tag = hmac.new(mk, head + ct, hashlib.sha256).digest()
    return head + ct + tag


def encrypt(plain, password, salt=None):
    salt = salt or os.urandom(16)
    return encrypt_with_master(plain, derive_master(password, salt), salt)


def decrypt(blob, password):
    """Returns the plain bytes. Raises ValueError for a wrong password, a changed file or a non-encrypted file."""
    blob = bytes(blob)
    if not is_encrypted(blob) or len(blob) < _HEAD + 32:
        raise ValueError("not an encrypted backup")
    salt = blob[len(MAGIC):len(MAGIC) + 16]
    nonce = blob[len(MAGIC) + 16:_HEAD]
    ct, tag = blob[_HEAD:-32], blob[-32:]
    ek, mk = _keys(derive_master(password, salt))
    if not hmac.compare_digest(hmac.new(mk, blob[:_HEAD] + ct, hashlib.sha256).digest(), tag):
        raise ValueError("wrong password or changed file")
    return _xor(ct, ek, nonce)
