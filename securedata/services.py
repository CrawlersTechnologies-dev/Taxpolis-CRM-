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


def summary(lead, profile, can_full):
    """What a screen may show without decrypting anything: only last-4 digits."""
    d = ProtectedDetails.objects.filter(lead=lead).first()
    return {
        'ssn': {'on_file': bool(d and d.ssn_last4), 'masked': mask_ssn(d.ssn_last4) if d else ''},
        'bank': {
            'on_file': bool(d and d.bank_last4), 'name': d.bank_name if d else '',
            'masked': mask_number(d.bank_last4) if d else '', 'routing_on_file': bool(d and d.bank_routing is not None),
        },
        'updated_at': d.updated_at if d else None,
        'can_edit': can_full, 'can_reveal': can_full,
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


def require_full_access(profile, allowed):
    if not allowed:
        raise PermissionDenied('Your role can see only the last 4 digits.')
