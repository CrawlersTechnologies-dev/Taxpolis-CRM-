"""Encrypt and decrypt sensitive text (SSN, bank details, salary).

Uses Fernet from the `cryptography` library: AES encryption plus a signature,
so a changed or wrong-key value is refused rather than read as garbage. The
keys live only in backend/.env (FIELD_ENCRYPTION_KEYS). The first key encrypts;
older keys are kept only so old values can still be read until they are
re-encrypted with `manage.py rotate_keys`.

Never print or log a key, a decrypted value or a ciphertext.
"""
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

PREFIX = 'enc1:'  # marks a stored value as ours, and lets the scheme change later


class DecryptionError(Exception):
    """A stored value could not be read: wrong or missing key, or the value was changed."""


@lru_cache(maxsize=8)
def _fernet(keys):
    if not keys:
        raise DecryptionError('No encryption key is set (FIELD_ENCRYPTION_KEYS in backend/.env).')
    return MultiFernet([Fernet(k.encode()) for k in keys])


def _current():
    return _fernet(tuple(settings.FIELD_ENCRYPTION_KEYS))


def is_encrypted(stored):
    return isinstance(stored, str) and stored.startswith(PREFIX)


def encrypt(text):
    return PREFIX + _current().encrypt(text.encode('utf-8')).decode('ascii')


def decrypt(stored):
    if not is_encrypted(stored):
        # Never hand back a value that was stored unencrypted by mistake.
        raise DecryptionError('A protected value in the database is not encrypted.')
    try:
        return _current().decrypt(stored[len(PREFIX):].encode('ascii')).decode('utf-8')
    except InvalidToken:
        raise DecryptionError('A protected value could not be decrypted (wrong key, or it was changed).') from None


def encrypt_bytes(data):
    """Encrypt a file's bytes. The result is what goes to disk."""
    return _current().encrypt(data)


def decrypt_bytes(blob):
    try:
        return _current().decrypt(blob)
    except InvalidToken:
        raise DecryptionError('A stored file could not be decrypted (wrong key, or it was changed).') from None


def rotate(stored):
    """The same value, re-encrypted with the newest key."""
    if not is_encrypted(stored):
        raise DecryptionError('A protected value in the database is not encrypted.')
    try:
        return PREFIX + _current().rotate(stored[len(PREFIX):].encode('ascii')).decode('ascii')
    except InvalidToken:
        raise DecryptionError('A protected value could not be decrypted (wrong key, or it was changed).') from None
