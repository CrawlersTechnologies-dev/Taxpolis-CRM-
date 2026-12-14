"""Billing's call list: clients to ring about an estimate, an unpaid invoice or missing bank details.

There is no telephone system connected yet, so Billing rings from their own phone (the number is a tap-to-call link)
and logs the outcome here. Clients who have not agreed to calls, or are marked Do not call, never appear.
"""
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Role
from audit import core as audit
from cases.models import Case, CaseEvent, CaseStatus
from cases.views import get_case

from .models import BillingCall

OUTCOMES = ['Connected · discussed estimate', 'Promised to pay', 'Bank details collected', 'Call back later', 'No answer', 'Wrong number', 'Ticket needed']
SETS = ('all', 'est', 'pay', 'bank')


def allowed(profile):
    if profile.role not in (Role.BILLING, Role.OWNER):
        raise PermissionDenied('Only Billing can use the call list.')


def why(case):
    if case.status == CaseStatus.BILLING:
        return 'Discuss the estimate and send the payment link'
    if case.status == CaseStatus.INVOICED:
        inv = getattr(case, 'invoice', None)
        return f'Payment pending ${inv.balance:,.2f}' if inv else 'Payment pending'
    return 'Collect refund bank details'


def needs_bank(case):
    details = getattr(case.lead, 'protected', None)
    return not (details and (details.bank_last4 or details.refund_by_cheque))  # a paper cheque settles the refund too


def _bank_line(lead):
    d = getattr(lead, 'protected', None)
    if not d or not d.bank_last4:
        return None
    return {'name': d.bank_name, 'masked': '••••' + d.bank_last4}


def queue(chosen):
    base = (Case.objects.filter(status__in=[CaseStatus.BILLING, CaseStatus.INVOICED, CaseStatus.PAID], lead__consent_call=True)
            .exclude(lead__status='dnc').select_related('lead', 'lead__protected', 'quote', 'invoice').prefetch_related('billing_calls__by', 'invoice__payments', 'estimates'))
    rows = []
    for c in base:
        bank = needs_bank(c)
        if chosen == 'est' and c.status != CaseStatus.BILLING:
            continue
        if chosen == 'pay' and c.status != CaseStatus.INVOICED:
            continue
        if chosen == 'bank' and not bank:
            continue
        if chosen == 'all' and c.status == CaseStatus.PAID and not bank:
            continue
        last = next(iter(c.billing_calls.all()), None)
        inv = getattr(c, 'invoice', None)
        quote = getattr(c, 'quote', None)
        ests = list(c.estimates.all())  # the latest version's tables, for the call card
        rows.append({'case_id': c.case_id, 'lead_id': c.lead.lead_id, 'file_no': c.file_no, 'name': c.lead.name, 'phone': phones.shown(c.lead.phone), 'alt_phone': phones.shown(c.lead.alt_phone), 'state': c.lead.state,
                     'status': c.status, 'status_label': c.get_status_display(), 'why': 'Collect refund bank details' if chosen == 'bank' or c.status == CaseStatus.PAID else why(c),
                     'bank_missing': bank, 'bank': _bank_line(c.lead), 'tables': ests[-1].tables if ests else [], 'lines': quote.lines if quote else [], 'fee': float(inv.total if inv else quote.total_amount) if (inv or quote) else 0.0,
                     'balance': float(inv.balance) if inv else None,
                     'last_call': {'outcome': last.outcome, 'notes': last.notes, 'at': last.at, 'by': last.by.full_name if last.by else ''} if last else None,
                     '_t': last.at.timestamp() if last else 0, '_since': c.status_since.timestamp()})
    rows.sort(key=lambda r: (r['_t'], r['_since']))
    for r in rows:
        r.pop('_t'), r.pop('_since')
    return rows


class DialerView(APIView):
    def get(self, request):
        allowed(request.user)
        chosen = request.query_params.get('set', 'all')
        chosen = chosen if chosen in SETS else 'all'
        return Response({'queue': queue(chosen), 'counts': {s: len(queue(s)) for s in SETS}, 'outcomes': OUTCOMES})

    def post(self, request):
        allowed(request.user)
        case = get_case(request, str(request.data.get('case', '')))
        outcome = request.data.get('outcome')
        if outcome not in OUTCOMES:
            return Response({'detail': 'Pick the outcome of the call.'}, status=http.HTTP_400_BAD_REQUEST)
        notes = str(request.data.get('notes', '')).strip()[:1000]
        try:
            duration = max(0, min(int(request.data.get('duration') or 0), 4 * 3600))
        except (TypeError, ValueError):
            duration = 0
        BillingCall.objects.create(case=case, by=request.user, outcome=outcome, notes=notes, duration=duration)
        CaseEvent.objects.create(case=case, kind='call', text=f'Call by {request.user.full_name} · {outcome}' + (f' · {notes}' if notes else ''), by=request.user, at=timezone.now())
        audit.record(request, 'billing.call', f'Logged a call: {outcome}', case.case_id)
        return Response({'ok': True})
