"""Client self sign-up. Nobody types a password: the email is verified with a 6-digit code before anything is created.

Rules:
- asking for a code always answers the same way, so nobody can find out which emails are already clients
- an email that already belongs to a client gets a normal sign-in code instead; a staff email gets nothing
- the code works once, for 15 minutes; 5 wrong tries lock it
- at most 1 code a minute and 5 an hour per email, 20 requests an hour per network address
- the terms must be accepted; consent to be contacted is recorded as given (yes or no)
- a verified sign-up becomes a lead (source "Portal sign-up", unassigned) shown in Admin -> New sign-ups
"""
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from billing.models import Referral
from cases.models import Case
from leads.models import US_STATES, Lead, LeadEvent, LeadSource, Visa, phone_key
from signin.codes import hash_code, make_code
from signin.log import client_ip, log_event
from signin.models import AuthEvent

from . import auth, onboarding
from .models import Signup, SignupRequest

CODE_MINUTES = 15
MAX_WRONG = 5
COUNTRIES = {'US': '+1', 'IN': '+91'}
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
TERMS_VERSION = '2026-01'
K = AuthEvent.Kind


class Invalid(Exception):
    """Something to fix in the form; the message is safe to show."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def clean_form(d):
    name = re.sub(r'\s+', ' ', str(d.get('name') or '')).strip()
    email = auth.normalise(d.get('email'))
    country = d.get('country') if d.get('country') in COUNTRIES else None
    digits = re.sub(r'\D', '', str(d.get('phone') or ''))
    answers = {}
    if 'answers' in d:  # the step-by-step sign-up: visa and state come from the answers
        try:
            answers = onboarding.clean(d.get('answers'))
        except onboarding.Invalid as err:
            raise Invalid(str(err), 'answers')
        d = {**d, 'visa': onboarding.lead_visa(answers), 'state': answers.get('state', 'Other')}
    visa = d.get('visa') if d.get('visa') in Visa.values else None
    state = d.get('state') if d.get('state') in US_STATES else 'Other'
    if len(name) < 2 or len(name) > 150:
        raise Invalid('Enter your full name.', 'name')
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise Invalid('Enter a valid email address.', 'email')
    if not country:
        raise Invalid('Choose your country code.', 'country')
    cc = COUNTRIES[country].lstrip('+')
    if digits.startswith(cc) and len(digits) > 10:
        digits = digits[len(cc):]
    if len(digits) != 10:
        raise Invalid('Enter your 10-digit mobile number without the country code.', 'phone')
    if not visa:
        raise Invalid('Choose your visa or status.', 'visa')
    if d.get('terms') is not True:
        raise Invalid('Please accept the terms and privacy policy to continue.', 'terms')
    return {'name': name, 'email': email, 'country': country, 'phone': f'{COUNTRIES[country]} {digits}', 'visa': visa, 'state': state,
            'consent': d.get('consent') is True, 'ref': str(d.get('ref') or '').strip()[:30], 'answers': answers}


def request_code(request, d):
    """Step 1. Raises Invalid for a form problem or auth.Throttled; otherwise looks the same to everyone."""
    f = clean_form(d)
    email = f['email']
    now = timezone.now()
    ip = client_ip(request)
    if ip and AuthEvent.objects.filter(kind=K.CLIENT_REQUEST, ip=ip, at__gt=now - timedelta(hours=1)).count() >= auth.PER_IP_HOUR:
        raise auth.Throttled(3600)
    log_event(request, K.CLIENT_REQUEST, email=email, detail='sign-up')
    sends = AuthEvent.objects.filter(kind=K.CLIENT_CODE_SENT, email=email)
    if sends.filter(at__gt=now - timedelta(minutes=1)).exists() or sends.filter(at__gt=now - timedelta(hours=1)).count() >= auth.PER_HOUR:
        return
    if Profile.objects.filter(email=email).exclude(role=Role.CLIENT).exists():
        return  # a staff address: nothing is sent
    if auth.client_profile(email) or Lead.objects.filter(email_key=email, case__isnull=False).exists():
        auth.request_code(request, email)  # already a client: they get a normal sign-in code
        return
    SignupRequest.objects.filter(email=email, used_at__isnull=True, replaced=False).update(replaced=True)
    rec = SignupRequest(email=email, name=f['name'], phone=f['phone'], country=f['country'], visa=f['visa'], state=f['state'], consent=f['consent'], ref=f['ref'], answers=f['answers'],
                        ip=ip or None, expires_at=now + timedelta(minutes=CODE_MINUTES))
    code = make_code()
    rec.code_hash = hash_code(rec.id, code)
    rec.save()
    send_mail('Confirm your email for Taxpolis', f'Your Taxpolis confirmation code is {code}\n\nIt works once and expires in {CODE_MINUTES} minutes.\n'
              'If you did not ask to create an account, ignore this email.', settings.DEFAULT_FROM_EMAIL, [email])
    log_event(request, K.CLIENT_CODE_SENT, email=email, detail='sign-up code')


def _lead_for(rec):
    """The lead for a verified sign-up: the one already on file for this email, or a new unassigned one."""
    existing = Lead.objects.filter(email_key=rec.email).first()
    if existing:
        return existing, False
    src = LeadSource.objects.get(prefix='PS')
    lead = Lead.objects.create(name=rec.name, email=rec.email, phone=rec.phone, visa=rec.visa, state=rec.state, source=src,
                               consent_call=rec.consent, consent_whatsapp=rec.consent, consent_sms=rec.consent,
                               notes='Signed up in the client portal.')
    other = Lead.objects.exclude(pk=lead.pk).filter(phone_key=phone_key(rec.phone)).first()
    text = 'Signed up in the client portal · email verified by code'
    if other:
        text += f' · same phone number as {other.lead_id} {other.name}, check before calling'
    LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, text=text)
    return lead, True


def verify(request, email, code):
    """Step 2. Creates the lead and the sign-up record and returns the client's profile, or raises auth.Refused."""
    email = auth.normalise(email)
    now = timezone.now()
    rec = SignupRequest.objects.filter(email=email, replaced=False, used_at__isnull=True).order_by('-created_at').first()
    if not rec and (auth.client_profile(email) or Lead.objects.filter(email_key=email, case__isnull=False).exists()):
        return auth.verify_code(request, email, code)  # already a client: step 1 emailed them a normal sign-in code
    if not rec or now > rec.expires_at:
        raise auth.Refused('This code has expired or was not found. Start again to get a new one.')
    if rec.locked_at:
        raise auth.Refused('Too many wrong codes. Try again in a few minutes.', 429)
    if hash_code(rec.id, code) != rec.code_hash:
        rec.wrong_tries += 1
        if rec.wrong_tries >= MAX_WRONG:
            rec.locked_at = now
            rec.save(update_fields=['wrong_tries', 'locked_at'])
            raise auth.Refused('Too many wrong codes. Start again in a few minutes.', 429)
        rec.save(update_fields=['wrong_tries'])
        left = MAX_WRONG - rec.wrong_tries
        raise auth.Refused(f'That code didn’t match. {left} {"try" if left == 1 else "tries"} left.', tries_left=left)
    return _create(request, rec, now)


@transaction.atomic
def _create(request, rec, now):
    """The code was right: make the lead, the sign-up record and the client account together, or none of them."""
    email = rec.email
    rec.used_at = now
    rec.save(update_fields=['used_at'])
    lead, created = _lead_for(rec)
    referrer = Case.objects.filter(ref_code__iexact=rec.ref).first() if rec.ref else None
    if referrer and referrer.lead_id != lead.pk and not Referral.objects.filter(lead=lead).exists():
        Referral.objects.create(lead=lead, referrer=referrer, approved_at=timezone.now())  # they signed up themselves: nothing to approve
        LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, text=f'Referred by {referrer.lead.name} (referral link)')
    su, made = Signup.objects.get_or_create(lead=lead, defaults={'country': rec.country, 'consent': rec.consent, 'terms_version': TERMS_VERSION,
                                                                 'ref_code': rec.ref if referrer else '', 'new_lead': created, 'answers': rec.answers or {}})
    if not made and rec.answers and not su.answers:
        su.answers = rec.answers
        su.save(update_fields=['answers'])
    profile, _ = Profile.objects.get_or_create(email=email, defaults={'role': Role.CLIENT, 'full_name': lead.name, 'status': Profile.Status.ACTIVE})
    from .activity import record
    record('signup', lead, None, 'referred' if referrer else 'portal')
    log_event(request, K.CLIENT_SIGNED_IN, email=email, profile=profile, detail='new sign-up, email verified')
    return profile
