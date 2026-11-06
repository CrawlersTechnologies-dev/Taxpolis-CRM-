"""Client sign-in for the portal: an emailed 6-digit code or a link. No Google account needed.

Rules:
- asking for a code always answers the same way, so nobody can find out which emails are clients
- only a client with a case can get a code; a staff email never can
- a code works once, for 15 minutes; 5 wrong tries lock it for 15 minutes
- at most 1 code a minute and 5 an hour per email, and 20 requests an hour per network address
- only keyed hashes are stored; every step is logged (never the code or the link)
"""
import hmac
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import Profile, Role
from leads.models import Lead
from signin.codes import hash_code, make_code
from signin.log import client_ip, log_event
from signin.models import AuthEvent

from .models import ClientCode

CODE_MINUTES = 15
MAX_WRONG = 5
LOCK_MINUTES = 15
PER_MINUTE = 1
PER_HOUR = 5
PER_IP_HOUR = 20
K = AuthEvent.Kind


class Throttled(Exception):
    def __init__(self, retry_after):
        super().__init__('Too many requests. Try again later.')
        self.retry_after = retry_after


class Refused(Exception):
    """The code or link can't be accepted; the message is safe to show."""

    def __init__(self, message, http_status=400, tries_left=None):
        super().__init__(message)
        self.http_status, self.tries_left = http_status, tries_left


def normalise(email):
    return (email or '').strip().lower()


def client_profile(email):
    """The client account for this email, made on first use. None unless this email belongs to a lead who has a case."""
    if Profile.objects.filter(email=email).exclude(role=Role.CLIENT).exists():
        return None
    lead = Lead.objects.filter(Q(case__isnull=False) | Q(signup__isnull=False), email_key=email).first()
    if not lead:
        return None
    profile, _ = Profile.objects.get_or_create(email=email, defaults={'role': Role.CLIENT, 'full_name': lead.name, 'status': Profile.Status.ACTIVE})
    return profile if profile.can_sign_in else None


def request_code(request, email):
    """Email a code and link if this is a client. Always looks the same to the caller."""
    email = normalise(email)
    now = timezone.now()
    ip = client_ip(request)
    if ip and AuthEvent.objects.filter(kind=K.CLIENT_REQUEST, ip=ip, at__gt=now - timedelta(hours=1)).count() >= PER_IP_HOUR:
        raise Throttled(3600)
    log_event(request, K.CLIENT_REQUEST, email=email)
    sends = AuthEvent.objects.filter(kind=K.CLIENT_CODE_SENT, email=email)
    if sends.filter(at__gt=now - timedelta(minutes=1)).exists() or sends.filter(at__gt=now - timedelta(hours=1)).count() >= PER_HOUR:
        return
    profile = client_profile(email)
    if not profile:
        return
    if ClientCode.objects.filter(profile=profile, locked_at__gt=now - timedelta(minutes=LOCK_MINUTES)).exists():
        return
    ClientCode.objects.filter(profile=profile, used_at__isnull=True, replaced=False).update(replaced=True)
    record = ClientCode(profile=profile, expires_at=now + timedelta(minutes=CODE_MINUTES))
    code, secret = make_code(), secrets.token_urlsafe(32)
    record.code_hash = hash_code(record.id, code)
    record.link_hash = hash_code(record.id, 'link:' + secret)
    record.save()
    link = f'{settings.PORTAL_URL}/?portal_token={record.id}.{secret}'
    send_mail(
        'Your Taxpolis sign-in code',
        f'Your Taxpolis sign-in code is {code}\n\nOr open this link to sign in: {link}\n\n'
        f'The code and link work once and expire in {CODE_MINUTES} minutes.\n'
        'If you did not ask to sign in, ignore this email.',
        settings.DEFAULT_FROM_EMAIL, [profile.email],
    )
    log_event(request, K.CLIENT_CODE_SENT, email=email, profile=profile, detail=f'expires in {CODE_MINUTES} min')


def _fail(request, record, profile, detail):
    log_event(request, K.CLIENT_CODE_WRONG, email=profile.email if profile else '', profile=profile, detail=detail)


def _guard(request, record, now):
    """The checks both ways of signing in share. Returns the profile."""
    profile = record.profile
    if record.replaced or record.used_at:
        _fail(request, record, profile, 'code no longer valid')
        raise Refused('This code or link is no longer valid. Ask for a new one.')
    if record.locked_at:
        _fail(request, record, profile, 'tried while locked')
        raise Refused('Too many wrong codes. Try again in a few minutes.', 429)
    if now > record.expires_at:
        _fail(request, record, profile, 'expired')
        raise Refused('This code or link has expired. Ask for a new one.')
    if not profile.can_sign_in or profile.role != Role.CLIENT:
        raise Refused('This account can’t sign in here.', 403)
    return profile


def _wrong(request, record, profile):
    record.wrong_tries += 1
    left = MAX_WRONG - record.wrong_tries
    if left <= 0:
        record.locked_at = timezone.now()
        record.save(update_fields=['wrong_tries', 'locked_at'])
        log_event(request, K.CLIENT_LOCKED, email=profile.email, profile=profile, detail=f'{MAX_WRONG} wrong codes')
        raise Refused('Too many wrong codes. Ask for a new one in 15 minutes.', 429)
    record.save(update_fields=['wrong_tries'])
    _fail(request, record, profile, f'{left} tries left')
    raise Refused(f'That code didn’t match. {left} {"try" if left == 1 else "tries"} left.', tries_left=left)


def _accept(request, record, profile):
    record.used_at = timezone.now()
    record.save(update_fields=['used_at'])
    if profile.status != Profile.Status.ACTIVE:
        profile.status = Profile.Status.ACTIVE
        profile.save(update_fields=['status', 'updated_at'])
    log_event(request, K.CLIENT_SIGNED_IN, email=profile.email, profile=profile, detail='emailed code or link')
    return profile


def verify_code(request, email, code):
    """Sign in with the 6-digit code. Raises Refused."""
    profile, problem = _verify_code(request, normalise(email), code)
    if problem:
        raise problem
    return profile


def verify_link(request, token):
    """Sign in with the emailed link's token (`<id>.<secret>`). Raises Refused."""
    profile, problem = _verify_link(request, token)
    if problem:
        raise problem
    return profile


# The two checks run inside a transaction and hand back the problem instead of raising it there,
# so the wrong-try count and the log entry are saved rather than rolled back.
@transaction.atomic
def _verify_code(request, email, code):
    now = timezone.now()
    profile = Profile.objects.filter(email=email, role=Role.CLIENT).first()
    codes = ClientCode.objects.select_for_update().filter(profile=profile).order_by('-created_at') if profile else ClientCode.objects.none()
    record = codes.filter(replaced=False).first() or codes.first()  # the live code if there is one, else the newest (to say why it is refused)
    if not record:
        _fail(request, None, None, 'no code for this email')
        return None, Refused('That code didn’t match. Ask for a new one.')
    try:
        _guard(request, record, now)
        if not hmac.compare_digest(hash_code(record.id, code), record.code_hash):
            _wrong(request, record, profile)
    except Refused as err:
        return None, err
    return _accept(request, record, profile), None


@transaction.atomic
def _verify_link(request, token):
    now = timezone.now()
    cid, _, secret = (token or '').partition('.')
    try:
        record = ClientCode.objects.select_for_update().select_related('profile').filter(pk=uuid.UUID(cid)).first()
    except ValueError:
        record = None
    if not record or not secret:
        _fail(request, None, None, 'unknown link')
        return None, Refused('This link is not valid. Ask for a new one.')
    try:
        profile = _guard(request, record, now)
    except Refused as err:
        return None, err
    if not hmac.compare_digest(hash_code(record.id, 'link:' + secret), record.link_hash):
        _fail(request, record, profile, 'wrong link secret')
        return None, Refused('This link is not valid. Ask for a new one.')
    return _accept(request, record, profile), None
