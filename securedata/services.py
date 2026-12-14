import json
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError

from audit import core as audit
from audit.models import AuditEntry

from .masking import format_ssn, last4, mask_number, mask_ssn
from .models import FamilyMember, ProtectedDetails
from .validators import clean_account, clean_routing, clean_ssn

REVEALS_PER_HOUR = 30
FIELDS = {'ssn': 'full SSN / ITIN', 'bank_routing': 'bank routing number', 'bank_account': 'bank account number',
          'pay_routing': 'tax payment routing number', 'pay_account': 'tax payment account number', 'family_ssn': 'family member SSN / ITIN'}
ACCOUNT_TYPES = ('checking', 'savings')
PAY_METHODS = {'direct_pay': 'IRS Direct Pay', 'auto_withdrawal': 'Auto withdrawal'}
MAX_FAMILY = 12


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
        'bank_account_type': d.bank_account_type if d else '',
        'pay': pay_summary(d),
        'family': family_summary(lead, can_full or bool(can_change)),
    }


def pay_summary(d):
    if not d or not d.pay_method:
        return {'method': '', 'method_label': '', 'amount': None, 'date': None, 'same_account': True, 'bank_name': '', 'masked': '', 'on_file': False,
                'routing_on_file': False, 'account_type': ''}
    return {'method': d.pay_method, 'method_label': PAY_METHODS.get(d.pay_method, ''), 'amount': str(d.pay_amount) if d.pay_amount is not None else None,
            'date': d.pay_date, 'same_account': d.pay_same_account, 'bank_name': d.pay_bank_name, 'masked': mask_number(d.pay_last4),
            'on_file': bool(d.pay_last4), 'routing_on_file': d.pay_routing is not None, 'account_type': d.pay_account_type}


def family_summary(lead, may_see_dob):
    return [{'id': m.pk, 'kind': m.kind, 'name': m.name, 'relation': m.relation, 'dob': m.dob if may_see_dob else None, 'dob_on_file': bool(m.dob),
             'ssn': {'on_file': bool(m.ssn_last4), 'masked': mask_ssn(m.ssn_last4)}} for m in FamilyMember.objects.filter(lead=lead)]


def _account_type(v):
    v = (v or '').strip().lower()
    if v and v not in ACCOUNT_TYPES:
        raise ValidationError({'detail': 'Account type is checking or savings.'})
    return v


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
    if 'bank_account_type' in data:
        d.bank_account_type = _account_type(data['bank_account_type'])
        changed.append('account type')
    changed += _save_pay(d, data)
    if not changed:
        raise ValidationError({'detail': 'Nothing to save.'})
    d.updated_by = by
    d.save()
    # Names of the fields only, never the values.
    audit.record(request, 'data.update', 'Updated protected details', f'{lead.lead_id} · {", ".join(changed)}')
    return d


def _save_pay(d, data):
    """The tax-payment fields, if any were sent. Returns the names of what changed (never values)."""
    changed = []
    if 'pay_method' in data:
        m = (data['pay_method'] or '').strip()
        if m and m not in PAY_METHODS:
            raise ValidationError({'detail': 'Choose Direct Pay or Auto withdrawal.'})
        d.pay_method = m
        if not m:  # no tax to pay: clear the whole record
            d.pay_amount = d.pay_date = d.pay_routing = d.pay_account = None
            d.pay_last4 = d.pay_bank_name = d.pay_account_type = ''
            d.pay_same_account = True
        changed.append('tax payment method')
    if d.pay_method:
        if 'pay_amount' in data:
            raw = str(data['pay_amount'] if data['pay_amount'] is not None else '').replace(',', '').replace('$', '').strip()
            try:
                amount = Decimal(raw) if raw else None
            except InvalidOperation:
                raise ValidationError({'detail': 'Enter the IRS amount due as a number, like 1250.50.'})
            if amount is not None and not (Decimal('0') <= amount <= Decimal('9999999.99')):
                raise ValidationError({'detail': 'The IRS amount due looks wrong. Check it.'})
            d.pay_amount = amount.quantize(Decimal('0.01')) if amount is not None else None
            changed.append('tax payment amount')
        if 'pay_date' in data:
            raw = (data['pay_date'] or '').strip() if isinstance(data['pay_date'], str) else data['pay_date']
            try:
                d.pay_date = date.fromisoformat(raw) if raw else None
            except (ValueError, TypeError):
                raise ValidationError({'detail': 'Enter the debit date as a real date.'})
            changed.append('debit date')
        if 'pay_same_account' in data:
            d.pay_same_account = bool(data['pay_same_account'])
            changed.append('tax payment account choice')
        if 'pay_bank_name' in data:
            d.pay_bank_name = (data['pay_bank_name'] or '').strip()[:80]
            changed.append('tax payment bank name')
        if 'pay_account_type' in data:
            d.pay_account_type = _account_type(data['pay_account_type'])
            changed.append('tax payment account type')
        if 'pay_routing' in data:
            v = (data['pay_routing'] or '').strip()
            d.pay_routing = clean_routing(v) if v else None
            changed.append('tax payment routing')
        if 'pay_account' in data:
            v = (data['pay_account'] or '').strip()
            d.pay_account, d.pay_last4 = (clean_account(v), last4(v)) if v else (None, '')
            changed.append('tax payment account')
        if d.pay_method == 'auto_withdrawal':
            if not d.pay_date:
                raise ValidationError({'detail': 'Auto withdrawal needs the debit date.'})
            if d.pay_date < timezone.localdate() and 'pay_date' in data:
                raise ValidationError({'detail': 'The debit date can’t be in the past.'})
            if not d.pay_same_account and not d.pay_account:
                raise ValidationError({'detail': 'Add the account to debit, or choose the refund account.'})
            if d.pay_same_account and not d.bank_account and 'pay_method' in data:
                raise ValidationError({'detail': 'Add the refund bank account first, or give a different account to debit.'})
    return changed


@sensitive_variables()
def reveal(lead, field, by, request, reason, member=None):
    """One full value, in plain text, after writing to the audit log. Needs a written reason."""
    if field not in FIELDS:
        raise ValidationError({'field': 'Choose ssn, bank_routing, bank_account, pay_routing, pay_account or family_ssn.'})
    reason = (reason or '').strip()
    if len(reason) < 5:
        raise ValidationError({'reason': 'Say why you need to see it (a few words). This is saved in the audit log.'})
    recent = AuditEntry.objects.filter(user_id=by.id, action='ssn.reveal', at__gte=timezone.now() - timedelta(hours=1)).count()
    if recent >= REVEALS_PER_HOUR:
        audit.record(request, 'ssn.limit', 'Too many full-detail views in an hour', lead.lead_id, 'blocked')
        raise Throttled(detail='You have viewed too many full details this hour. Try again later or ask the Owner.')
    who = ''
    if field == 'family_ssn':
        m = FamilyMember.objects.filter(lead=lead, pk=member).first() if member else None
        value, who = (m.ssn if m else None), (f' · {m.get_kind_display().lower()} #{m.pk}' if m else '')
    else:
        d = ProtectedDetails.objects.filter(lead=lead).first()
        value = getattr(d, field) if d else None
    if not value:
        raise ValidationError({'field': 'That detail is not on file.'})
    # Log first: if the log cannot be written, nothing is shown.
    audit.record(request, 'ssn.reveal', f'Viewed {FIELDS[field]}', f'{lead.lead_id}{who} · {reason[:120]}')
    return format_ssn(value) if field in ('ssn', 'family_ssn') else value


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


# ---- spouse and dependents
def _member_fields(data, instance=None):
    out = {}
    if 'name' in data or instance is None:
        name = re.sub(r'\s+', ' ', str(data.get('name') or '')).strip()
        if len(name) < 2:
            raise ValidationError({'detail': 'Enter the full name.'})
        out['name'] = name[:150]
    if 'relation' in data:
        out['relation'] = re.sub(r'\s+', ' ', str(data.get('relation') or '')).strip()[:40]
    if 'dob' in data:
        raw = data['dob']
        try:
            dob = date.fromisoformat(raw) if raw else None
        except (ValueError, TypeError):
            raise ValidationError({'detail': 'Enter the date of birth as a real date.'})
        if dob and not (date(1900, 1, 1) <= dob <= timezone.localdate()):
            raise ValidationError({'detail': 'The date of birth looks wrong.'})
        out['dob'] = dob
    return out


@sensitive_variables()
@transaction.atomic
def save_member(lead, by, request, data, member_id=None):
    """Add (or change) the spouse or a dependent. An SSN / ITIN is only changed when one is sent; an empty one clears it."""
    existing = FamilyMember.objects.filter(lead=lead, pk=member_id).first() if member_id else None
    if member_id and not existing:
        raise ValidationError({'detail': 'That family member was not found.'})
    kind = existing.kind if existing else data.get('kind')
    if kind not in FamilyMember.Kind.values:
        raise ValidationError({'detail': 'Choose spouse or dependent.'})
    if not existing:
        if FamilyMember.objects.filter(lead=lead).count() >= MAX_FAMILY:
            raise ValidationError({'detail': f'Up to {MAX_FAMILY} family members.'})
        if kind == 'spouse' and FamilyMember.objects.filter(lead=lead, kind='spouse').exists():
            raise ValidationError({'detail': 'A spouse is already added. Change that one.'})
    fields = _member_fields(data, existing)
    m = existing or FamilyMember(lead=lead, kind=kind)
    for k, v in fields.items():
        setattr(m, k, v)
    if 'ssn' in data:
        v = (data['ssn'] or '').strip()
        m.ssn, m.ssn_last4 = (clean_ssn(v), last4(v)) if v else (None, '')
    m.updated_by = by
    m.save()
    audit.record(request, 'data.family', 'Changed a family member' if existing else 'Added a family member', f'{lead.lead_id} · {kind} #{m.pk}')  # never the name or number
    return m


@transaction.atomic
def delete_member(lead, by, request, member_id):
    m = FamilyMember.objects.filter(lead=lead, pk=member_id).first()
    if not m:
        raise ValidationError({'detail': 'That family member was not found.'})
    audit.record(request, 'data.family', 'Removed a family member', f'{lead.lead_id} · {m.kind} #{m.pk}')
    m.delete()
