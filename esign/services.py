from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from cases.models import CaseEvent, CaseStatus
from cases.permissions import can_act_on_case
from securedata.scan import sensitive_kind
from work.models import Notification, Task
from work.notify import tell

from .models import CONTACT_CHANNELS, RECEIVED_VIA, SignatureContact, SignatureRequest


def _support_only(by, case):
    """Contacting, recording and verifying are Support's job (the Support module switch on the Roles screen)."""
    if not has(by, 'mod.support'):
        raise PermissionDenied('Only the Support team can do this.')
    if case.status != CaseStatus.ESIGN:
        raise ValidationError('This case is not waiting for a signature.')


def _text(value, what, minimum=0, maximum=300):
    value = (value or '').strip()
    if len(value) < minimum:
        raise ValidationError(f'Enter {what}.')
    if sensitive_kind(value):
        raise ValidationError(f'{what.capitalize()} seems to contain an SSN or account number. Remove it.')
    return value[:maximum]


def _event(case, text, by):
    CaseEvent.objects.create(case=case, kind='esign', text=text, by=by)


@transaction.atomic
def start(request, case, by, summary, instructions):
    """The CPA finishes the filing work: the case moves to E-signature and Support gets a task."""
    if not can_act_on_case(by, case) or case.status != CaseStatus.IN_PROGRESS:
        raise PermissionDenied('Only the assigned CPA can finish filing work, and only while it is in progress.')
    summary, instructions = _text(summary, 'a work summary', 3, 1000), _text(instructions, 'instructions for Support', 3, 500)
    from securedata.ssnrule import require_ssn
    require_ssn(request, case, by, 'finish filing work')
    SignatureRequest.objects.create(case=case, work_summary=summary, sent_by=by)
    case.status, case.status_since, case.support_note = CaseStatus.ESIGN, timezone.now(), instructions
    case.save(update_fields=['status', 'status_since', 'support_note'])
    _event(case, 'Filing work complete; waiting for the client’s signature', by)
    Task.objects.filter(lead=case.lead, assignee=by, done=False).update(done=True, done_at=timezone.now())
    Task.objects.create(title=f'Get signature: {case.lead.name} ({case.file_no or case.case_id})', role=Role.SUPPORT, lead=case.lead,
                        due_at=timezone.now() + timedelta(days=2))
    from billing.services import ask_for_numbers
    ask_for_numbers(case, Role.SUPPORT)  # still missing family numbers or the US address: Support collects them
    tell(f'E-signature needed from {case.lead.name}: {instructions}', case.lead, roles=[Role.SUPPORT, Role.OWNER], skip=by)
    audit.record(request, 'esign.start', 'Finished filing work; sent for signature', case.case_id)


@transaction.atomic
def contact(request, case, by, channel, note):
    _support_only(by, case)
    sig = case.signature
    if sig.status != SignatureRequest.Status.SENT:
        raise ValidationError('The client has already signed.')
    if channel not in CONTACT_CHANNELS:
        raise ValidationError('Choose how you contacted the client.')
    note = _text(note, 'a note', 2)
    SignatureContact.objects.create(request=sig, channel=channel, note=note, by=by)
    _event(case, f'Client contacted by {channel}', by)
    audit.record(request, 'esign.contact', 'Contacted the client about signing', f'{case.case_id} · {channel}')


@transaction.atomic
def record_signed(request, case, by, name, via):
    _support_only(by, case)
    sig = case.signature
    if sig.status != SignatureRequest.Status.SENT:
        raise ValidationError('The signature is already recorded.')
    name = _text(name, 'the name the client signed with', 2, 150)
    if via not in RECEIVED_VIA:
        raise ValidationError('Choose how the signed form reached you.')
    sig.status, sig.signed_at, sig.signed_name, sig.received_via, sig.recorded_by = (
        SignatureRequest.Status.SIGNED, timezone.now(), name, via, by)
    sig.save()
    _event(case, f'{case.lead.name} signed Form 8879 (received by {via.lower()})', by)
    audit.record(request, 'esign.signed', 'Recorded the client’s signature', f'{case.case_id} · via {via}')


@transaction.atomic
def verify(request, case, by):
    _support_only(by, case)
    sig = case.signature
    if sig.status != SignatureRequest.Status.SIGNED:
        raise ValidationError('Record the client’s signature first.')
    now = timezone.now()
    sig.status, sig.verified_at, sig.verified_by = SignatureRequest.Status.VERIFIED, now, by
    sig.save()
    case.status, case.status_since = CaseStatus.VERIFIED, now
    case.save(update_fields=['status', 'status_since'])
    _event(case, 'Signature verified by support', by)
    Task.objects.filter(lead=case.lead, role=Role.SUPPORT, done=False, title__startswith='Get signature').update(done=True, done_at=now)
    if case.exec_cpa:
        Notification.objects.create(recipient=case.exec_cpa, lead=case.lead,
                                    text=f'Signature verified for {case.lead.name}. Ready to file.')
    tell(f'{case.lead.name} signature verified · ready to close', case.lead, roles=[Role.OWNER], skip=by)
    audit.record(request, 'esign.verify', 'Verified the client’s signature', case.case_id)


# ---- the client signs Form 8879 in the portal ----
import re  # noqa: E402
import unicodedata  # noqa: E402

from accounts.models import Profile  # noqa: E402

from .models import MAX_WRONG_NAMES, UNLOCK_HOW  # noqa: E402


class SigningRefused(Exception):
    """The signature can't be taken; the message is safe to show. `locked` means signing is now paused."""

    def __init__(self, message, locked=False, tries_left=None):
        super().__init__(message)
        self.locked, self.tries_left = locked, tries_left


def norm(name):
    """A name compared without capitals, accents, dots, apostrophes, hyphens or extra spaces."""
    s = unicodedata.normalize('NFKD', str(name or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[.’']", '', s).replace('-', ' ')
    return re.sub(r'\s+', ' ', s).strip()


def clean_typed(name):
    """Only letters, spaces, hyphens, apostrophes and dots are allowed in the typed name."""
    return re.sub(r'\s{2,}', ' ', re.sub(r"[^A-Za-zÀ-ɏ .'’-]", '', str(name or ''))).strip()[:60]


def legal_names(case):
    """The names that count as the client's legal name: the name on file, and the first + last name on the tax questionnaire."""
    from questionnaire.services import load
    names = {norm(case.lead.name)}
    a = load(case)
    if a.get('first_name') and a.get('last_name'):
        names.add(norm(f"{a['first_name']} {a['last_name']}"))
    return {n for n in names if n}


def portal_sign(request, case, name, agreed):
    sig = SignatureRequest.objects.get(pk=case.signature.pk)
    if case.status != CaseStatus.ESIGN or sig.status != SignatureRequest.Status.SENT:
        raise SigningRefused('This form is not waiting for your signature.')
    if sig.locked_at:
        raise SigningRefused('Signing is paused to protect your return. Our Support team will contact you to confirm your identity.', locked=True)
    typed = clean_typed(name)
    n = norm(typed)
    if len(n) < 3 or ' ' not in n:
        raise SigningRefused('Type your first and last name.')
    if agreed is not True:
        raise SigningRefused('Tick the box to agree that your typed name is your legal electronic signature.')
    if n not in legal_names(case):
        # counted in one step in the database, and kept even though this call ends in an error (so two quick tries can't both slip through)
        SignatureRequest.objects.filter(pk=sig.pk).update(wrong_names=F('wrong_names') + 1)
        sig.refresh_from_db()
        left = MAX_WRONG_NAMES - sig.wrong_names
        _event_client(case, f'Signature name did not match ({sig.wrong_names} of {MAX_WRONG_NAMES})')
        if left <= 0:
            SignatureRequest.objects.filter(pk=sig.pk, locked_at__isnull=True).update(locked_at=timezone.now())
            for p in Profile.objects.filter(role__in=[Role.SUPPORT, Role.OWNER, Role.COMPLIANCE], status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=p, lead=case.lead, text=f'{case.lead.name} typed the wrong name {MAX_WRONG_NAMES} times on Form 8879 · signing locked, confirm identity')
            audit.record(request, 'esign.locked', f'Signing locked after {MAX_WRONG_NAMES} wrong names', case.case_id, result='alert')  # the typed name is never logged
            raise SigningRefused('Signing is paused to protect your return. Our Support team will contact you to confirm your identity.', locked=True)
        # the expected name is never shown, only that it did not match
        raise SigningRefused(f'That name doesn’t match the name on your return. Check the spelling. {left} attempt{"s" if left > 1 else ""} left.', tries_left=left)
    now = timezone.now()
    with transaction.atomic():
        sig.status, sig.signed_at, sig.signed_name, sig.received_via, sig.wrong_names = SignatureRequest.Status.SIGNED, now, typed, 'Client portal', 0
        sig.save()
        _event_client(case, f'{case.lead.name} signed Form 8879 in the portal')
    Task.objects.filter(lead=case.lead, role=Role.SUPPORT, done=False, title__startswith='Get signature').update(title=f'Verify signature: {case.lead.name} ({case.file_no or case.case_id})')
    tell(f'{case.lead.name} signed Form 8879 in the portal · verify the signature', case.lead, roles=[Role.SUPPORT, Role.OWNER])
    audit.record(request, 'esign.portal_signed', 'Client signed Form 8879 in the portal', case.case_id)
    from portal.activity import record
    record('sign', case.lead, case)


def _event_client(case, text):
    CaseEvent.objects.create(case=case, kind='esign', text=text, by_client=True)


@transaction.atomic
def unlock(request, case, by, how):
    """Support or the Owner lets the client sign again, after confirming who they are."""
    if by.role != Role.OWNER and not has(by, 'mod.support'):
        raise PermissionDenied('Only Support or the Owner can unlock signing.')
    sig = getattr(case, 'signature', None)
    if not sig or not sig.locked_at:
        raise ValidationError('Signing is not locked on this case.')
    if how not in UNLOCK_HOW:
        raise ValidationError('Say how you confirmed who the client is.')
    sig.wrong_names, sig.locked_at = 0, None
    sig.save(update_fields=['wrong_names', 'locked_at'])
    _event(case, f'Signing unlocked by {by.full_name} · identity confirmed by {how.lower()}', by)
    audit.record(request, 'esign.unlocked', f'Unlocked signing ({how})', case.case_id)
