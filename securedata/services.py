import json
import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError

from audit import core as audit
from audit.models import AuditEntry

from .masking import format_ssn, last4, mask_number, mask_ssn
from .models import ProtectedDetails
from .validators import clean_account, clean_routing, clean_ssn

REVEALS_PER_HOUR = 30
FIELDS = {'ssn': 'full SSN / ITIN', 'bank_routing': 'bank routing number', 'bank_account': 'bank account number'}


def summary(lead, profile, can_full, can_change=None):
    """What a screen may show without decrypting anything: only last-4 digits."""
    d = ProtectedDetails.objects.filter(lead=lead).first()
    return {
        'ssn': {'on_file': bool(d and d.ssn_last4), 'masked': mask_ssn(d.ssn_last4) if d else ''},
        'bank': {
            'on_file': bool(d and d.bank_last4), 'name': d.bank_name if d else '',
            'masked': mask_number(d.bank_last4) if d else '', 'routing_on_file': bool(d and d.bank_routing is not None),
        },
        'updated_at': d.updated_at if d else None,
        'can_edit': can_full if can_change is None else can_change, 'can_reveal': can_full,
        'cheque': cheque_summary(d, profile),
    }


@sensitive_variables()  # keep values out of error pages if something breaks in development
@transaction.atomic
def save(lead, by, request, data):
    """Set or clear details. Only the fields that are sent are changed; an empty value clears a field."""
    d, _ = ProtectedDetails.objects.get_or_create(lead=lead)
    changed = []
    if 'ssn' in data:
        v = (data['ssn'] or '').strip()
        d.ssn, d.ssn_last4 = (clean_ssn(v), last4(v)) if v else (None, '')
        changed.append('SSN')
    if 'bank_routing' in data:
        v = (data['bank_routing'] or '').strip()
        d.bank_routing = clean_routing(v) if v else None
        changed.append('bank routing')
    if 'bank_account' in data:
        v = (data['bank_account'] or '').strip()
        d.bank_account, d.bank_last4 = (clean_account(v), last4(v)) if v else (None, '')
        changed.append('bank account')
    if 'bank_name' in data:
        d.bank_name = (data['bank_name'] or '').strip()[:80]
        changed.append('bank name')
    if not changed:
        raise ValidationError({'detail': 'Nothing to save.'})
    d.updated_by = by
    d.save()
    # Names of the fields only, never the values.
    audit.record(request, 'data.update', 'Updated protected details', f'{lead.lead_id} · {", ".join(changed)}')
    return d


@sensitive_variables()
def reveal(lead, field, by, request, reason):
    """One full value, in plain text, after writing to the audit log. Needs a written reason."""
    if field not in FIELDS:
        raise ValidationError({'field': 'Choose ssn, bank_routing or bank_account.'})
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise ValidationError({'reason': 'Say why you need to see it (a few words). This is saved in the audit log.'})
    recent = AuditEntry.objects.filter(user_id=by.id, action='ssn.reveal', at__gte=timezone.now() - timedelta(hours=1)).count()
    if recent >= REVEALS_PER_HOUR:
        audit.record(request, 'ssn.limit', 'Too many full-detail views in an hour', lead.lead_id, 'blocked')
        raise Throttled(detail='You have viewed too many full details this hour. Try again later or ask the Owner.')
    d = ProtectedDetails.objects.filter(lead=lead).first()
    value = getattr(d, field) if d else None
    if not value:
        raise ValidationError({'field': 'That detail is not on file.'})
    # Log first: if the log cannot be written, nothing is shown.
    audit.record(request, 'ssn.reveal', f'Viewed {FIELDS[field]}', f'{lead.lead_id} · {reason[:120]}')
    return format_ssn(value) if field == 'ssn' else value


def require_full_access(profile, allowed, what='see more than the last 4 digits'):
    if not allowed:
        raise PermissionDenied(f'Your role can’t {what}.')


# ---- refund by paper cheque
CHEQUE_ROLES = ('cpa', 'process', 'billing', 'support', 'owner')
CHEQUE_VIA = ['Phone call', 'Email', 'WhatsApp', 'Client portal', 'In person']


def can_set_cheque(profile):
    return profile.role in CHEQUE_ROLES


def cheque_address(d):
    try:
        return json.loads(d.cheque_address) if d and d.cheque_address else None
    except ValueError:
        return None


def cheque_summary(d, profile):
    on = bool(d and d.refund_by_cheque)
    out = {'on': on, 'can_set': can_set_cheque(profile), 'city': d.cheque_city if on else '', 'via': d.cheque_via if on else '', 'note': d.cheque_note if on else '',
           'at': d.cheque_at if on else None, 'bank_kept': bool(d and d.bank_last4)}
    if on and can_set_cheque(profile):
        out['address'] = cheque_address(d)  # needed to mail it; the people who may set it may read it
    return out


def has_refund_destination(d):
    """Is the refund settled? Either bank details are on file or the client chose a paper cheque."""
    return bool(d and (d.bank_last4 or d.refund_by_cheque))


def _clean_address(a):
    a = a or {}
    out = {k: re.sub(r'\s+', ' ', str(a.get(k) or '')).strip()[:80] for k in ('street', 'apt', 'city', 'state', 'zip')}
    if not (out['street'] and out['city'] and out['state']):
        raise ValidationError({'detail': 'Add the street, city and state the cheque is mailed to.'})
    if not re.fullmatch(r'\d{5}(-\d{4})?', out['zip']):
        raise ValidationError({'detail': 'ZIP must be 5 digits (or ZIP+4).'})
    return out


@transaction.atomic
def set_cheque(lead, by, request, address, via, note):
    if not can_set_cheque(by):
        raise PermissionDenied('Your role can’t change how the refund is paid.')
    if via not in CHEQUE_VIA:
        raise ValidationError({'detail': 'Say how the client asked.'})
    a = _clean_address(address)
    d, _ = ProtectedDetails.objects.get_or_create(lead=lead)
    was = d.refund_by_cheque
    d.refund_by_cheque, d.cheque_address = True, json.dumps(a)
    d.cheque_city = ', '.join(x for x in (a['city'], a['state']) if x)
    d.cheque_via, d.cheque_note = via, str(note or '').strip()[:200]
    if not was:
        d.cheque_at, d.cheque_by = timezone.now(), by
    d.updated_by = by
    d.save()
    audit.record(request, 'data.cheque', 'Updated the paper cheque address' if was else 'Set the refund to a paper cheque', lead.lead_id)  # the address itself is never logged
    return d, was


@transaction.atomic
def clear_cheque(lead, by, request):
    if not can_set_cheque(by):
        raise PermissionDenied('Your role can’t change how the refund is paid.')
    d = ProtectedDetails.objects.filter(lead=lead, refund_by_cheque=True).first()
    if not d:
        raise ValidationError({'detail': 'This refund is not set to a paper cheque.'})
    d.refund_by_cheque, d.cheque_address, d.cheque_city, d.cheque_via, d.cheque_note, d.cheque_at, d.cheque_by = False, None, '', '', '', None, None
    d.updated_by = by
    d.save()
    audit.record(request, 'data.cheque', 'Switched the refund back to direct deposit', lead.lead_id)
    return d
