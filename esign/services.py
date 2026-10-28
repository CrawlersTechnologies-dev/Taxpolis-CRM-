from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from cases.models import CaseEvent, CaseStatus
from cases.permissions import can_act_on_case
from securedata.scan import sensitive_kind
from work.models import Notification, Task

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
    SignatureRequest.objects.create(case=case, work_summary=summary, sent_by=by)
    case.status, case.status_since, case.support_note = CaseStatus.ESIGN, timezone.now(), instructions
    case.save(update_fields=['status', 'status_since', 'support_note'])
    _event(case, 'Filing work complete; waiting for the client’s signature', by)
    Task.objects.filter(lead=case.lead, assignee=by, done=False).update(done=True, done_at=timezone.now())
    Task.objects.create(title=f'Get signature: {case.lead.name} ({case.file_no or case.case_id})', role=Role.SUPPORT, lead=case.lead,
                        due_at=timezone.now() + timedelta(days=2))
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
    audit.record(request, 'esign.verify', 'Verified the client’s signature', case.case_id)
