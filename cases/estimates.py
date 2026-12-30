"""The CPA's tax planning estimate (prototype 2889-3004 and 104_feerange).

The estimate is what the client could expect: up to six tables (for example TP and SP), each a list of lines like "Federal" with a
refund (positive) or an amount due (negative), plus the fee Taxpolis charges for preparing the return. The CPA sends it to Billing,
and may revise it later: every revision is kept as a new version so Billing sees what changed.
"""
from datetime import timedelta
from decimal import Decimal, DecimalException

from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from work.models import Task
from work.notify import tell

from . import services
from .models import CaseEstimate, CaseEvent, CaseStatus, EstimateSent

MAX_TABLES = 6
HEADS = ['Tax planning estimation', 'Tax estimate', 'Amended return estimate', 'Prior year estimate', 'Business return estimate', 'State return estimate']
FEE_LINE = 'Tax preparation fee'


def _text(value, limit, label):
    value = str(value or '').strip()
    if len(value) > limit:
        raise ValueError(f'{label} can be at most {limit} characters.')
    return value


def _amount(value):
    try:
        amount = Decimal(str(value)).quantize(Decimal('0.01'))
    except (ValueError, TypeError, DecimalException):
        raise ValueError('Enter an amount on every row (use a negative number for amounts due).')
    if not amount.is_finite() or abs(amount) > 10_000_000:
        raise ValueError('Enter an amount on every row (use a negative number for amounts due).')
    return float(amount)


def clean_tables(tables):
    if not isinstance(tables, list) or not tables:
        raise ValueError('Add at least one estimate.')
    if len(tables) > MAX_TABLES:
        raise ValueError(f'At most {MAX_TABLES} estimates per client.')
    out = []
    for t in tables:
        if not isinstance(t, dict):
            raise ValueError('Add at least one estimate.')
        rows = []
        for r in t.get('rows') or []:
            p, a = str((r or {}).get('p') or '').strip(), (r or {}).get('a')
            if not p and str(a if a is not None else '').strip() == '':
                continue  # a row left empty is ignored
            if not p:
                raise ValueError('Every row needs a particular, e.g. Federal.')
            if str(a if a is not None else '').strip() == '':
                raise ValueError('Enter an amount on every row (use a negative number for amounts due).')
            rows.append({'p': _text(p, 60, 'A particular'), 'a': _amount(a)})
        if not rows:
            raise ValueError('Every estimate needs at least one row.')
        out.append({'head': _text(t.get('head') or HEADS[0], 60, 'A heading') or HEADS[0], 'title': _text(t.get('title'), 60, 'An estimate name'), 'rows': rows})
    return out


def versions(case):
    return list(case.estimates.select_related('by'))


def can_prepare(profile, case):
    """The CPA quoting this file (or the Owner), while it waits for the estimate."""
    from .permissions import can_act_on_case
    return case.status == CaseStatus.CPA_REVIEW and can_act_on_case(profile, case)


def can_send(profile, case):
    """Billing (and the Owner) send the estimate to the client, once there is one and until the case closes."""
    return profile.role in (Role.BILLING, Role.OWNER) and case.status != CaseStatus.CLOSED and case.estimates.exists()


CHANNEL_LABEL = {'whatsapp': 'WhatsApp', 'email': 'Email', 'sms': 'SMS'}


def send_to_client(request, case, by, channel, subject, body, attach_files=False):
    """Message the client the latest estimate through the normal conversation rules (consent, channel, no SSNs), then log it."""
    from messaging import conversations
    if not can_send(by, case):
        raise ValueError('You can’t send this estimate to the client now.')
    latest = case.estimates.order_by('-version').first()
    html = None
    if channel == 'email':  # the same tables as the preview, built from the saved estimate
        from .estimate_email import build_html
        html = build_html(latest.tables, (body or '').strip())
    files = []
    if attach_files and channel == 'email':  # the CPA's estimate files go with the email
        from .estimate_files import attachments
        files = attachments(case)
    conversations.send(request, by, case.lead, channel, subject, body, html=html, attachments=files or None)
    sent = EstimateSent.objects.create(case=case, version=latest.version, channel=channel, by=by)
    label = CHANNEL_LABEL.get(channel, channel)
    with_files = f' · with {len(files)} file{"" if len(files) == 1 else "s"}' if files else ''
    CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(), text=f'Estimate v{latest.version} sent to client by {by.full_name} · {label}{with_files}')
    Task.objects.filter(lead=case.lead, done=False, title__startswith='Send revised estimate').update(done=True, done_at=timezone.now())
    return sent


def can_revise(profile, case):
    """The Owner, or the CPA on this file, once an estimate exists and until the case closes. Billing too while the case is with them
    (estimate sent, invoice made or not): they may change the refund / due amounts, not the fee (that is Change fee, inside the CPA's range)."""
    if case.status in (CaseStatus.CLOSED, CaseStatus.CPA_REVIEW) or not case.estimates.exists():
        return False
    if profile.role == Role.BILLING:
        return case.status in (CaseStatus.BILLING, CaseStatus.INVOICED)
    return profile.role == Role.OWNER or (profile.role == Role.CPA and profile.pk in (case.review_cpa_id, case.exec_cpa_id))


def revises_fee(profile):
    """Whether this person's revisions may change the fee: everyone but Billing; Billing too when the Owner allows it (Admin → Case rules)."""
    if profile.role != Role.BILLING:
        return True
    from .caserules import rule
    return rule('billing_fee_edit')


@transaction.atomic
def save_estimate(case, by, data):
    """Send the first estimate to Billing (the case moves on), or save a revision of it. Returns the new version."""
    first = case.status == CaseStatus.CPA_REVIEW
    if first:
        services._require_questionnaire_complete(case, 'Estimate not sent to Billing')
    previous = case.estimates.order_by('-version').first()
    if not first and previous and by.role == Role.BILLING:  # Billing changes the amounts (and the fee only if allowed): range and CPA notes stay as the CPA set them
        data = {**data, 'fee': data.get('fee') if revises_fee(by) else previous.fee, 'fee_min': previous.fee_min, 'fee_max': previous.fee_max,
                'last_fee': previous.last_fee, 'last_remarks': previous.last_remarks, 'details': previous.details}
        from .caserules import rule
        if not rule('min_fee_on'):
            data['fee_min'] = None  # the minimum is off: it doesn't limit Billing's fee
    tables = clean_tables(data.get('tables'))
    fee = services._optional_money(data.get('fee'), 'estimation fee')
    if fee is None or fee <= 0:
        raise ValueError('Enter the estimation fee.')
    fee_min, fee_max = services._optional_money(data.get('fee_min'), 'minimum fee'), services._optional_money(data.get('fee_max'), 'maximum fee')
    last_fee = services._optional_money(data.get('last_fee'), 'last year fee')
    if fee_max is not None and fee_max <= 0:
        raise ValueError('Enter a valid maximum fee.')
    if fee_min is not None and fee_max is not None and fee_min > fee_max:
        raise ValueError('The minimum fee can’t be more than the maximum fee.')
    if fee_min is not None and fee < fee_min:
        raise ValueError('The estimation fee is below the minimum fee.')
    if fee_max is not None and fee > fee_max:
        raise ValueError('The estimation fee is above the maximum fee.')
    last_remarks, details = _text(data.get('last_remarks'), 300, 'The last year fee remarks'), _text(data.get('details'), 2000, 'The details')
    note, change = _text(data.get('note'), 1000, 'The note for billing'), _text(data.get('change'), 1000, 'The change note')

    if not first and not can_revise(by, case):
        raise ValueError('This estimate can’t be revised by you now.')
    if not first and not change:
        raise ValueError('Say what changed so Billing can explain it to the client.')
    version = (previous.version if previous else 0) + 1
    est = CaseEstimate.objects.create(case=case, version=version, tables=tables, fee=fee, last_fee=last_fee, last_remarks=last_remarks, details=details,
                                      note=note if first else (previous.note if previous else ''), change_note='' if first else change,
                                      fee_min=fee_min, fee_max=fee_max, by=by)
    name = case.lead.name
    if first:
        services.submit_quotation(case, [{'svc': FEE_LINE, 'amt': float(fee)}], note, by, fee_min, fee_max, last_fee)
        CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(),
                                 text=f'Estimate sent to Billing · {len(tables)} estimate{"s" if len(tables) > 1 else ""} · fee ${fee:,.2f}')
        return est
    quote = getattr(case, 'quote', None)
    if quote and case.status == CaseStatus.BILLING:  # Billing hasn't made the invoice yet, so the fee it will use follows the revision
        quote.lines, quote.total_amount, quote.fee_min, quote.fee_max, quote.last_fee, quote.by = [{'svc': FEE_LINE, 'amt': float(fee)}], fee, fee_min, fee_max, last_fee, by
        quote.save()
    moved = f' · fee ${previous.fee:,.2f} → ${fee:,.2f}' if previous and previous.fee != fee else ''
    CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(), text=f'Estimate revised to v{version} by {by.full_name}{moved} · {change}')
    if by.role == Role.BILLING:  # the CPA on the file hears that Billing changed their figures
        tell(f'Billing revised the estimate for {name} to v{version} · {change}', case.lead, roles=[Role.OWNER],
             people=[case.review_cpa, case.exec_cpa], skip=by)
    else:
        tell(f'Revised estimate v{version} for {name} · share it with the client', case.lead, roles=[Role.BILLING, Role.OWNER], skip=by)
    Task.objects.create(title=f'Send revised estimate to {name}', role=Role.BILLING, lead=case.lead, due_at=timezone.now() + timedelta(hours=4))
    return est
