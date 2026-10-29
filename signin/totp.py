"""Authenticator-app codes (TOTP, RFC 6238) and the recovery codes that back them up.

Written with the standard library only: HMAC-SHA1 over the 30-second step, 6 digits, so it works with Google
Authenticator, Microsoft Authenticator, Authy, 1Password and the rest. The secret is stored encrypted."""
import base64
import hmac
import secrets
import struct
import time
import uuid
from datetime import timedelta
from urllib.parse import quote

import jwt
from django.conf import settings
from django.utils import timezone

from accounts.models import Profile

from .codes import hash_code
from .log import log_event
from .models import AuthEvent, RecoveryCode, TotpDevice

STEP = 30
DIGITS = 6
DRIFT = (-1, 0, 1)  # accept the code from the step before and after, for clocks a few seconds apart
MAX_WRONG = 5
LOCK_MINUTES = 15
CHALLENGE_MINUTES = 5
RECOVERY_COUNT = 10
RECOVERY_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I to mix up
AUDIENCE = 'taxpolis-2fa'
ISSUER = 'taxpolis'


# ---- the code itself ----

def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii').rstrip('=')


def _key(secret):
    return base64.b32decode(secret + '=' * (-len(secret) % 8))


def code_at(secret, step):
    digest = hmac.new(_key(secret), struct.pack('>Q', step), 'sha1').digest()
    offset = digest[-1] & 15
    number = (struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS
    return f'{number:0{DIGITS}d}'


def match(secret, code, last_step=0, now=None):
    """The step this code belongs to, if it is right and newer than the last one used; otherwise None."""
    code = (code or '').strip().replace(' ', '')
    if not (code.isdigit() and len(code) == DIGITS):
        return None
    current = int((now if now is not None else time.time()) // STEP)
    for drift in DRIFT:
        step = current + drift
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def uri(email, secret):
    label = quote(f'Taxpolis:{email}')
    return f'otpauth://totp/{label}?secret={secret}&issuer=Taxpolis&algorithm=SHA1&digits={DIGITS}&period={STEP}'


def spaced(secret):
    return ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))


# ---- recovery codes ----

def _norm(code):
    return (code or '').strip().upper().replace('-', '').replace(' ', '')


def _hash(profile, code):
    return hash_code(uuid.UUID(int=profile.pk), 'recovery:' + _norm(code))


def make_recovery_codes(profile):
    """Ten fresh single-use codes (the old ones stop working). Returned once, never stored in the clear."""
    RecoveryCode.objects.filter(profile=profile).delete()
    out = []
    for _ in range(RECOVERY_COUNT):
        raw = ''.join(secrets.choice(RECOVERY_ALPHABET) for _ in range(8))
        RecoveryCode.objects.create(profile=profile, code_hash=_hash(profile, raw))
        out.append(f'{raw[:4]}-{raw[4:]}')
    return out


def use_recovery_code(profile, code):
    row = RecoveryCode.objects.filter(profile=profile, code_hash=_hash(profile, code), used_at__isnull=True).first()
    if not row:
        return False
    row.used_at = timezone.now()
    row.save(update_fields=['used_at'])
    return True


def recovery_left(profile):
    return RecoveryCode.objects.filter(profile=profile, used_at__isnull=True).count()


# ---- devices ----

def confirmed(profile):
    return TotpDevice.objects.filter(profile=profile, confirmed_at__isnull=False).first()


def start_setup(profile):
    """A new, not yet confirmed secret (replacing any earlier unconfirmed one). A confirmed app is never replaced here."""
    if confirmed(profile):
        raise ValueError('already set up')
    device, _ = TotpDevice.objects.update_or_create(profile=profile, defaults={'secret': new_secret(), 'confirmed_at': None, 'last_step': 0})
    return device


def confirm_setup(profile, code):
    """Turn the pending secret on if the first code is right. Returns the recovery codes, or None if the code is wrong."""
    device = TotpDevice.objects.filter(profile=profile, confirmed_at__isnull=True).first()
    step = match(device.secret, code) if device else None
    if not step:
        return None
    device.confirmed_at, device.last_step = timezone.now(), step
    device.save(update_fields=['confirmed_at', 'last_step'])
    return make_recovery_codes(profile)


class Locked(Exception):
    pass


def check_second_step(request, profile, code):
    """Accept an authenticator code or a recovery code, or return False. Raises Locked after too many wrong tries."""
    now = timezone.now()
    since = now - timedelta(minutes=LOCK_MINUTES)
    wrong = AuthEvent.objects.filter(kind=AuthEvent.Kind.TOTP_WRONG, profile=profile, at__gt=since).count()
    if wrong >= MAX_WRONG:
        if not AuthEvent.objects.filter(kind=AuthEvent.Kind.TOTP_LOCKED, profile=profile, at__gt=since).exists():
            log_event(request, AuthEvent.Kind.TOTP_LOCKED, email=profile.email, profile=profile, detail=f'{MAX_WRONG} wrong codes')
        raise Locked()
    device = confirmed(profile)
    if device:
        step = match(device.secret, code, device.last_step)
        if step:
            device.last_step = step
            device.save(update_fields=['last_step'])
            log_event(request, AuthEvent.Kind.TOTP_OK, email=profile.email, profile=profile)
            return True
    if use_recovery_code(profile, code):
        log_event(request, AuthEvent.Kind.RECOVERY_USED, email=profile.email, profile=profile, detail=f'{recovery_left(profile)} left')
        return True
    log_event(request, AuthEvent.Kind.TOTP_WRONG, email=profile.email, profile=profile, detail=f'{MAX_WRONG - wrong - 1} tries left')
    return False


# ---- the short-lived pass between the emailed code and the authenticator step ----

def make_challenge(profile, stage):
    now = timezone.now()
    claims = {'iss': ISSUER, 'aud': AUDIENCE, 'sub': str(profile.id), 'stage': stage, 'jti': str(uuid.uuid4()),
              'iat': int(now.timestamp()), 'exp': int((now + timedelta(minutes=CHALLENGE_MINUTES)).timestamp())}
    return jwt.encode(claims, settings.AUTH_TOKEN_SIGNING_KEY, algorithm='HS256')


def read_challenge(token, stage):
    """The profile this challenge was issued to, or None if it is forged, expired or for a different step."""
    try:
        claims = jwt.decode(token, settings.AUTH_TOKEN_SIGNING_KEY, algorithms=['HS256'], audience=AUDIENCE, issuer=ISSUER,
                            leeway=10, options={'require': ['exp', 'sub', 'aud', 'iss', 'stage']})
    except jwt.PyJWTError:
        return None
    if claims['stage'] != stage:
        return None
    profile = Profile.objects.filter(pk=claims['sub']).first() if str(claims['sub']).isdigit() else None
    return profile if profile and profile.can_sign_in else None
