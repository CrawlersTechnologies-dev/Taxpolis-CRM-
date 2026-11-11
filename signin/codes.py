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
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from accounts.models import Profile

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


class CodeProblem(Exception):
    """The code can't be accepted; the message is safe to show."""

    def __init__(self, message, http_status=400, tries_left=None, retry_after=None):
        super().__init__(message)
        self.http_status, self.tries_left, self.retry_after = http_status, tries_left, retry_after


def check_code(request, code_id, code):
    """Accept the code or raise CodeProblem. Returns the EmailCode on success.

    Works once, for 10 minutes; 5 wrong tries lock it; the comparison takes
    the same time whether the code is close or not. Every try is logged.
    """
    record = (EmailCode.objects.select_for_update().select_related('profile').filter(pk=code_id).first()
              if _is_uuid(code_id) else None)
    if not record or record.replaced or record.used_at:
        log_event(request, AuthEvent.Kind.OTP_WRONG, profile=record and record.profile,
                  email=record.profile.email if record else '', detail='code no longer valid')
        raise CodeProblem('This code is no longer valid. Sign in with Google again.')
    profile = record.profile
    now = timezone.now()
    if record.locked_at:
        log_event(request, AuthEvent.Kind.OTP_WRONG, email=profile.email, profile=profile, detail='tried while locked')
        wait = int((record.locked_at + timedelta(minutes=LOCK_MINUTES) - now).total_seconds())
        raise CodeProblem('Too many wrong codes. Sign in with Google again in a few minutes.', 429,
                          retry_after=max(wait, 0))
    if now > record.expires_at:
        log_event(request, AuthEvent.Kind.OTP_EXPIRED, email=profile.email, profile=profile)
        raise CodeProblem('This code has expired. Ask for a new one.')
    if not profile.can_sign_in:
        raise CodeProblem('This account is deactivated. Contact your Admin.', 403)

    if not hmac.compare_digest(hash_code(record.id, code), record.code_hash):
        record.wrong_tries += 1
        left = MAX_WRONG - record.wrong_tries
        if left <= 0:
            record.locked_at = now
            record.save(update_fields=['wrong_tries', 'locked_at'])
            log_event(request, AuthEvent.Kind.OTP_LOCKED, email=profile.email, profile=profile,
                      detail=f'{MAX_WRONG} wrong codes')
            raise CodeProblem('Too many wrong codes. Sign in with Google again in 15 minutes.', 429,
                              retry_after=LOCK_MINUTES * 60)
        record.save(update_fields=['wrong_tries'])
        log_event(request, AuthEvent.Kind.OTP_WRONG, email=profile.email, profile=profile,
                  detail=f'{left} tries left')
        raise CodeProblem(f'That code didn’t match. {left} {"try" if left == 1 else "tries"} left.', tries_left=left)

    # One Google account per person: refuse if this Google account is someone else's.
    if Profile.objects.filter(google_sub=record.google_sub).exclude(pk=profile.pk).exists():
        log_event(request, AuthEvent.Kind.OTP_WRONG, email=profile.email, profile=profile,
                  detail='Google account already linked to another person')
        raise CodeProblem('This Google account is linked to another team member. Contact your Admin.', 403)
    record.used_at = now
    record.save(update_fields=['used_at'])
    profile.google_sub = record.google_sub
    profile.status = Profile.Status.ACTIVE
    profile.save(update_fields=['google_sub', 'status', 'updated_at'])
    log_event(request, AuthEvent.Kind.OTP_OK, email=profile.email, profile=profile)
    return record


def resend_code(request, code_id):
    """A fresh code for the same Google sign-in, within 30 minutes of it."""
    record = EmailCode.objects.select_related('profile').filter(pk=code_id).first() if _is_uuid(code_id) else None
    if (not record or record.used_at or record.replaced or record.locked_at
            or timezone.now() - record.created_at > timedelta(minutes=30)):
        raise CodeProblem('Sign in with Google again to get a new code.')
    return send_code(request, record.profile, record.google_sub, kind=AuthEvent.Kind.OTP_RESENT)


def _is_uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def tell_support(request, profile):
    """A notice (never the code) to the central support address when an agent asks for a sign-in code, so odd requests can be spotted."""
    to = getattr(settings, 'SUPPORT_NOTICE_EMAIL', '')
    if not to or profile.role != 'caller':
        return
    try:
        ip = request.META.get('REMOTE_ADDR', 'unknown') if request else 'unknown'
        ua = (request.META.get('HTTP_USER_AGENT', '') if request else '')[:120]
        lines = [f'{profile.full_name} ({profile.email}) asked for a sign-in code at {timezone.now():%Y-%m-%d %H:%M} UTC.',
                 f'Network address: {ip}', f'Device: {ua or "unknown"}', '',
                 'The code was sent only to their own email address. If they did not ask for it, tell the Owner.']
        body = chr(10).join(lines)
        send_mail(f'Taxpolis: sign-in code requested by {profile.full_name}', body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=True)
    except Exception:
        pass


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
    tell_support(request, profile)
    return record
