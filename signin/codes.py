"""The emailed 6-digit sign-in code: made, stored and sent safely.

Rules (agreed in the auth plan):
- made with the secrets module; only a keyed hash is stored
- expires in 10 minutes; works once
- 5 wrong tries lock it, and no new code is sent for 15 minutes
- at most 1 code a minute and 5 an hour per email
- every send is logged (never the code itself)
"""
import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .log import log_event
from .models import AuthEvent, EmailCode

CODE_MINUTES = 10
MAX_WRONG = 5
LOCK_MINUTES = 15
SENDS_PER_MINUTE = 1
SENDS_PER_HOUR = 5
SEND_KINDS = [AuthEvent.Kind.OTP_SENT, AuthEvent.Kind.OTP_RESENT]


class TooSoon(Exception):
    """No code can be sent right now; retry_after says how many seconds to wait."""

    def __init__(self, message, retry_after):
        super().__init__(message)
        self.retry_after = retry_after


def make_code():
    return f'{secrets.randbelow(10 ** 6):06d}'


def hash_code(code_id, code):
    """Keyed hash (HMAC-SHA256 with the server's secret key), tied to this code's id."""
    key = settings.AUTH_TOKEN_SIGNING_KEY.encode()
    return hmac.new(key, f'{code_id}:{code}'.encode(), hashlib.sha256).hexdigest()


def mask_email(email):
    """sudeep@example.com -> s••••p@example.com, to show where the code went."""
    name, _, domain = email.partition('@')
    shown = name[0] + '•' * max(len(name) - 2, 1) + (name[-1] if len(name) > 1 else '')
    return f'{shown}@{domain}'


def check_send_allowed(profile):
    """Raise TooSoon if a code can't be sent to this person right now."""
    now = timezone.now()
    locked = EmailCode.objects.filter(profile=profile, locked_at__gt=now - timedelta(minutes=LOCK_MINUTES)).first()
    if locked:
        wait = int((locked.locked_at + timedelta(minutes=LOCK_MINUTES) - now).total_seconds()) + 1
        raise TooSoon('Too many wrong codes. Try again in a few minutes.', wait)
    sends = AuthEvent.objects.filter(email=profile.email, kind__in=SEND_KINDS)
    last_minute = sends.filter(at__gt=now - timedelta(minutes=1)).order_by('-at').first()
    if last_minute:
        raise TooSoon('A code was just sent. Wait a minute before asking for another.',
                      int((last_minute.at + timedelta(minutes=1) - now).total_seconds()) + 1)
    hour = list(sends.filter(at__gt=now - timedelta(hours=1)).order_by('at').values_list('at', flat=True))
    if len(hour) >= SENDS_PER_HOUR:
        raise TooSoon('Too many codes sent in the last hour. Try again later.',
                      int((hour[0] + timedelta(hours=1) - now).total_seconds()) + 1)


def send_code(request, profile, google_sub, kind=AuthEvent.Kind.OTP_SENT):
    """Make a new code, store its hash, email it. Older unused codes stop working."""
    check_send_allowed(profile)
    EmailCode.objects.filter(profile=profile, used_at__isnull=True, replaced=False).update(replaced=True)
    record = EmailCode(profile=profile, google_sub=google_sub,
                       expires_at=timezone.now() + timedelta(minutes=CODE_MINUTES))
    code = make_code()
    record.code_hash = hash_code(record.id, code)
    record.save()
    send_mail(
        'Your Taxpolis sign-in code',
        f'Your Taxpolis sign-in code is {code}\n\n'
        f'It expires in {CODE_MINUTES} minutes and works once.\n'
        'If you did not just sign in with Google, ignore this email and tell your Admin.',
        settings.DEFAULT_FROM_EMAIL, [profile.email],
    )
    log_event(request, kind, email=profile.email, profile=profile, detail=f'expires in {CODE_MINUTES} min')
    return record
