"""IRS / state dues: a client who owes tax after filing. Billing records it after payment; Support helps pay it (or it is paid by
IRS direct debit that the CPA adds to the return). The debit account is encrypted; every full view is logged."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from audit.models import AuditEntry
from cases.models import CaseEvent, CaseStatus
from cases.views import get_case
from securedata.masking import last4, mask_number
from securedata.validators import clean_account, clean_routing
from work.models import Notification, Task

from .models import IrsDues

HOW = ['IRS Direct Pay', 'EFTPS', 'Debit / credit card (IRS approved processor)', 'Payment plan (installment agreement)', 'Check / money order by mail',
       'State website payment', 'Client paid on their own']
METHODS = {'support': 'Support helps the client pay after filing', 'debit': 'IRS takes it from the client’s bank account (direct debit on the return)',
           'self': 'Client pays on their own (IRS Direct Pay / card)', 'plan': 'Payment plan (installment agreement)'}
VIA = ['Phone call', 'Email', 'WhatsApp', 'Client portal', 'In person']
MAX_REVEALS_PER_HOUR = 30
HELP_TASK = 'Help {name} clear dues'
DEBIT_TASK = 'Add IRS direct debit to the return: '


def money(v):
    return f'${v:,.2f}'


def amount(value, label):
    try:
        d = Decimal(str(value if value not in (None, '') else 0)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        raise ValidationError(f'Enter {label} as a number.')
    if d < 0 or d > 10_000_000:
        raise ValidationError(f'Enter a valid {label}.')
    return d


def is_billing(u):
    return u.role in (Role.BILLING, Role.OWNER)


def is_support(u):
    return u.role == Role.OWNER or (u.role == Role.SUPPORT and has(u, 'mod.support'))


def is_cpa_on(u, case):
    return u.role == Role.OWNER or (u.role == Role.CPA and u.pk in (case.review_cpa_id, case.exec_cpa_id))


def can_see_debit(u):
    return u.role in (Role.BILLING, Role.OWNER, Role.CPA)


def filed(case):
    return case.status in (CaseStatus.FILED, CaseStatus.CLOSED)


def row(case, d, u):
    out = {'case_id': case.case_id, 'lead_id': case.lead.lead_id, 'file_no': case.file_no, 'name': case.lead.name, 'case_status': case.status,
           'case_status_label': case.get_status_display(), 'filed': filed(case),
           'fed': float(d.fed), 'state': float(d.state), 'total': float(d.fed + d.state), 'method': d.method, 'method_label': METHODS[d.method],
           'status': d.status, 'note': d.note, 'by': d.by.full_name if d.by else '', 'at': d.created_at, 'owner': d.owner.full_name if d.owner else '',
           'owner_id': d.owner_id, 'how': d.how, 'cleared_note': d.cleared_note, 'cleared_at': d.cleared_at}
    return out


def debit_json(d, u):
    if not d.debit_authorised:
        return None
    out = {'fed': float(d.debit_fed), 'state': float(d.debit_state), 'date': d.debit_date, 'via': d.debit_via, 'holder': d.debit_holder, 'bank': d.debit_bank,
           'type': d.debit_type, 'last4': d.debit_last4, 'same': d.debit_same,
           'entered': {'by': d.entered_by.full_name if d.entered_by else '', 'at': d.entered_at} if d.entered_at else None,
           'set_by': d.debit_by.full_name if d.debit_by else '', 'set_at': d.debit_at}
    return out


def detail(case, u):
    d = IrsDues.objects.select_related('by', 'owner', 'entered_by', 'debit_by').filter(case=case).first()
    can_debit = can_see_debit(u)
    return {
        'dues': row(case, d, u) if d else None,
        'debit': debit_json(d, u) if d and can_debit else None,
        'can': {'record': is_billing(u) and case.status != CaseStatus.CLOSED, 'support': is_support(u) and bool(d), 'debit': is_billing(u) and bool(d) and not filed(case),
                'added': bool(d and d.debit_authorised and not d.entered_at and is_cpa_on(u, case) and not filed(case)),
                'reveal': bool(d and d.debit_authorised and u.role in (Role.CPA, Role.OWNER) and has(u, 'data.ssn'))},
        'methods': METHODS, 'how': HOW, 'via': VIA,
    }


def _get_dues(case):
    d = IrsDues.objects.filter(case=case).first()
    if not d:
        raise ValidationError('No dues are recorded for this case.')
    return d


def _event(case, text, by):
    CaseEvent.objects.create(case=case, kind='payment', text=text, by=by, at=timezone.now())


class DuesView(APIView):
    def get(self, request, case_id):
        return Response(detail(get_case(request, case_id), request.user))

    @transaction.atomic
    def post(self, request, case_id):
        """Billing records (or changes) what the client owes the IRS / the state, and how it will be paid."""
        case = get_case(request, case_id)
        u = request.user
        if not is_billing(u):
            raise PermissionDenied('Only Billing can record dues.')
        if case.status == CaseStatus.CLOSED:
            raise ValidationError('This case is closed.')
        r = request.data
        fed, st = amount(r.get('fed'), 'the federal amount'), amount(r.get('state'), 'the state amount')
        if fed + st <= 0:
            raise ValidationError('Enter the federal or state amount.')
        method = r.get('method') or 'support'
        if method not in METHODS:
            raise ValidationError('Pick how the client will pay.')
        note = str(r.get('note') or '').strip()[:300]
        d = IrsDues.objects.filter(case=case).first()
        if d and d.status == 'cleared':
            raise ValidationError('These dues were cleared. Reopen them first.')
        new = d is None
        if new:
            d = IrsDues(case=case, by=u)
        d.fed, d.state, d.method, d.note = fed, st, method, note
        d.save()
        wording = f'federal {money(fed)}' if fed and not st else f'state {money(st)}' if st and not fed else f'federal {money(fed)} + state {money(st)}'
        _event(case, f'Dues {"recorded" if new else "updated"} by {u.full_name}: {wording} · {METHODS[method]}', u)
        if method == 'support' and new:
            Task.objects.create(title=HELP_TASK.format(name=case.lead.name), role=Role.SUPPORT, lead=case.lead, due_at=timezone.now() + timedelta(days=2))
            for p in Profile.objects.filter(role=Role.SUPPORT, status=Profile.Status.ACTIVE):
                Notification.objects.create(recipient=p, text=f'{case.lead.name} wants help paying IRS / state dues ({wording})', lead=case.lead)
        audit.record(request, 'dues.record', f'{"Recorded" if new else "Updated"} IRS dues ({money(fed + st)})', case.case_id)
        return Response(detail(case, u))


class DuesStatusView(APIView):
    """Support helps / clears / reopens. Clearing says how it was paid."""

    @transaction.atomic
    def post(self, request, case_id):
        case = get_case(request, case_id)
        u = request.user
        if not is_support(u):
            raise PermissionDenied('Only Support can do this.')
        d = _get_dues(case)
        act = request.data.get('action')
        now = timezone.now()
        if act == 'help':
            if d.status == 'cleared':
                raise ValidationError('These dues were already cleared.')
            d.status = 'helping'
            d.owner = d.owner or u
            _event(case, f'Support helping with dues · {u.full_name}', u)
        elif act == 'clear':
            how = request.data.get('how')
            if how not in HOW:
                raise ValidationError('Say how it was paid.')
            d.status, d.how, d.cleared_note, d.cleared_at, d.cleared_by = 'cleared', how, str(request.data.get('note') or '').strip()[:300], now, u
            Task.objects.filter(lead=case.lead, done=False, title=HELP_TASK.format(name=case.lead.name)).update(done=True, done_at=now)
            _event(case, f'Dues cleared · {how}' + (f' · {d.cleared_note}' if d.cleared_note else '') + f' · {u.full_name}', u)
            if d.by_id and d.by_id != u.pk:
                Notification.objects.create(recipient=d.by, text=f'{case.lead.name}’s IRS / state dues were cleared by {u.full_name} ({how})', lead=case.lead)
        elif act == 'reopen':
            d.status, d.how, d.cleared_note, d.cleared_at, d.cleared_by = 'open', '', '', None, None
            _event(case, f'Dues reopened · {u.full_name}', u)
        else:
            raise ValidationError('Pick an action.')
        d.save()
        audit.record(request, 'dues.' + act, f'Dues {act} ({money(d.fed + d.state)})', case.case_id)
        return Response(detail(case, u))


class DebitView(APIView):
    """Billing collects the account the IRS will debit; the CPA adds it to the return."""

    @transaction.atomic
    def put(self, request, case_id):
        case = get_case(request, case_id)
        u = request.user
        if not is_billing(u):
            raise PermissionDenied('Only Billing can set up the direct debit.')
        if filed(case):
            raise ValidationError('The return is already filed. Direct debit has to be on the return.')
        d = IrsDues.objects.filter(case=case).first()
        if not d:
            raise ValidationError('Record the dues first.')
        if d.entered_at:
            raise ValidationError('The CPA already added the debit to the return.')
        r = request.data
        fed, st = amount(r.get('fed'), 'the federal amount'), amount(r.get('state'), 'the state amount')
        if fed + st <= 0:
            raise ValidationError('Enter the federal or state amount.')
        if r.get('authorised') is not True:
            raise ValidationError('Tick the box once the client has authorised the debit.')
        try:
            when = date.fromisoformat(str(r.get('date')))
        except ValueError:
            raise ValidationError('Pick the debit date.')
        if when < timezone.localdate():
            raise ValidationError('The debit date can’t be in the past.')
        via = r.get('via') if r.get('via') in VIA else None
        if not via:
            raise ValidationError('Say how the client agreed.')
        first = not d.debit_authorised
        if r.get('same'):
            from securedata.models import ProtectedDetails
            p = ProtectedDetails.objects.filter(lead=case.lead).first()
            if not (p and p.bank_account and p.bank_routing):
                raise ValidationError('There are no refund bank details on file to reuse.')
            d.debit_holder, d.debit_bank, d.debit_type = case.lead.name, p.bank_name, d.debit_type or 'Checking'
            d.debit_routing, d.debit_account, d.debit_last4, d.debit_same = p.bank_routing, p.bank_account, p.bank_last4, True
        else:
            holder, bank = str(r.get('holder') or '').strip()[:80], str(r.get('bank') or '').strip()[:80]
            if not holder or not bank:
                raise ValidationError('Add the account holder and bank name.')
            if r.get('type') not in ('Checking', 'Savings'):
                raise ValidationError('Pick checking or savings.')
            acct = str(r.get('account') or '').strip()
            if acct or not d.debit_account:  # blank keeps the one on file
                if acct != str(r.get('account2') or '').strip():
                    raise ValidationError('Account numbers don’t match.')
                d.debit_account, d.debit_last4 = clean_account(acct), last4(acct)
            routing = str(r.get('routing') or '').strip()
            if routing or not d.debit_routing:
                d.debit_routing = clean_routing(routing)
            d.debit_holder, d.debit_bank, d.debit_type, d.debit_same = holder, bank, r['type'], False
        d.debit_fed, d.debit_state, d.debit_date, d.debit_via, d.debit_authorised = fed, st, when, via, True
        d.debit_by, d.debit_at, d.method = u, timezone.now(), 'debit'
        d.fed, d.state = fed, st
        d.save()
        _event(case, f'IRS direct debit set up by {u.full_name} · {money(fed + st)} · {d.debit_bank} ····{d.debit_last4} on {when:%b %d, %Y} · client agreed by {via.lower()}', u)
        if first:
            cpa = case.exec_cpa or case.review_cpa
            if cpa:
                Task.objects.create(title=DEBIT_TASK + case.lead.name, assignee=cpa, lead=case.lead, due_at=timezone.now() + timedelta(days=1))
                Notification.objects.create(recipient=cpa, text=f'{case.lead.name} wants the IRS to debit {money(fed + st)} from their bank · add it to the return', lead=case.lead)
        audit.record(request, 'dues.debit', 'IRS direct debit ' + ('set up' if first else 'updated'), case.case_id)  # never the account
        return Response(detail(case, u))


class DebitAddedView(APIView):
    """The CPA has put the debit on the return."""

    @transaction.atomic
    def post(self, request, case_id):
        case = get_case(request, case_id)
        u = request.user
        d = _get_dues(case)
        if not (d.debit_authorised and is_cpa_on(u, case)) or filed(case):
            raise PermissionDenied('Only the CPA on this file can mark it, before filing.')
        if d.entered_at:
            raise ValidationError('Already marked.')
        now = timezone.now()
        d.entered_at, d.entered_by = now, u
        d.save()
        Task.objects.filter(lead=case.lead, done=False, title__startswith=DEBIT_TASK).update(done=True, done_at=now)
        _event(case, f'IRS direct debit added to the return by {u.full_name}', u)
        if d.debit_by_id:
            Notification.objects.create(recipient=d.debit_by, text=f'IRS direct debit is on {case.lead.name}’s return', lead=case.lead)
        audit.record(request, 'dues.debit_added', 'IRS direct debit added to the return', case.case_id)
        return Response(detail(case, u))


class DebitRevealView(APIView):
    """One full number of the debit account, after a reason is written to the audit log first."""

    def post(self, request, case_id):
        case = get_case(request, case_id)
        u = request.user
        d = _get_dues(case)
        if not (d.debit_authorised and u.role in (Role.CPA, Role.OWNER) and has(u, 'data.ssn')):
            raise PermissionDenied('Your role can’t see the full account.')
        field = request.data.get('field')
        if field not in ('routing', 'account'):
            raise ValidationError('Choose routing or account.')
        reason = str(request.data.get('reason') or '').strip()
        if len(reason) < 5:
            raise ValidationError('Say why you need to see it (a few words). This is saved in the audit log.')
        recent = AuditEntry.objects.filter(user_id=u.id, action='ssn.reveal', at__gte=timezone.now() - timedelta(hours=1)).count()
        if recent >= MAX_REVEALS_PER_HOUR:
            audit.record(request, 'ssn.limit', 'Too many full-detail views in an hour', case.case_id, 'blocked')
            raise Throttled(detail='You have viewed too many full details this hour. Try again later or ask the Owner.')
        value = d.debit_routing if field == 'routing' else d.debit_account
        audit.record(request, 'ssn.reveal', f'Viewed the IRS debit {field} number', f'{case.case_id} · {reason[:120]}')
        res = Response({'value': value})
        res['Cache-Control'] = 'no-store'
        return res


class SupportListView(APIView):
    """Support's IRS dues list."""

    def get(self, request):
        u = request.user
        if not (is_support(u) or u.role == Role.COMPLIANCE):
            raise PermissionDenied('This list is for Support.')
        qs = list(IrsDues.objects.select_related('case', 'case__lead', 'by', 'owner').order_by('created_at'))
        rows = [row(d.case, d, u) for d in qs]
        f = request.query_params.get('filter', 'ready')
        tests = {'ready': lambda r: r['status'] == 'open' and r['filed'] and r['method'] == 'support', 'helping': lambda r: r['status'] == 'helping',
                 'wait': lambda r: r['status'] != 'cleared' and not r['filed'], 'mine': lambda r: r['status'] != 'cleared' and r['owner_id'] == u.pk,
                 'cleared': lambda r: r['status'] == 'cleared', 'all': lambda r: True}
        if f not in tests:
            f = 'ready'
        openrows = [r for r in rows if r['status'] != 'cleared']
        return Response({'filter': f, 'counts': {k: sum(1 for r in rows if t(r)) for k, t in tests.items()},
                         'owed': sum(r['total'] for r in openrows), 'owed_clients': len(openrows), 'rows': [r for r in rows if tests[f](r)],
                         'how': HOW, 'can_act': is_support(u)})


def auto_clear_on_filing(case, by):
    """The return was filed with the direct debit on it: the dues are taken care of."""
    d = IrsDues.objects.filter(case=case).first()
    if d and d.debit_authorised and d.entered_at and d.status != 'cleared':
        d.status, d.how, d.cleared_at, d.cleared_by = 'cleared', 'IRS direct debit (on the return)', timezone.now(), by
        d.cleared_note = f'{d.debit_bank} ····{d.debit_last4} on {d.debit_date:%b %d, %Y}'
        d.save()
        Task.objects.filter(lead=case.lead, done=False, title=HELP_TASK.format(name=case.lead.name)).update(done=True, done_at=timezone.now())
        _event(case, 'Dues cleared · IRS direct debit (on the return)', by)
