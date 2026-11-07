"""Owner controls: fix what went wrong on a case. Every change needs a reason and is written to the case history and the audit log
with the old and the new value. The normal screens still follow the workflow; these are for corrections only."""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from signin.staff import IsOwner
from work.models import Notification

from .models import Case, CaseEvent, CaseStatus, current_tax_year

ACTIONS = ('agent', 'status', 'details', 'invoice', 'void_payment')


def _money(v, what):
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        raise ValidationError(f'Enter the {what} as a number.')
    if d < 0 or d > 100000:
        raise ValidationError(f'The {what} must be between 0 and 100,000.')
    return d.quantize(Decimal('0.01'))


def _log(request, case, what, reason):
    CaseEvent.objects.create(case=case, kind='admin', text=f'{what} by {request.user.full_name} · reason: {reason}', by=request.user, at=timezone.now())
    audit.record(request, 'case.override', what[:190], case.case_id)


class CaseOverrideView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    @transaction.atomic
    def post(self, request, case_id):
        case = Case.objects.select_related('lead', 'agent').filter(case_id=case_id.upper()).first()
        if not case:
            raise Http404
        d = request.data
        action = d.get('action')
        if action not in ACTIONS:
            raise ValidationError('Choose what to change.')
        reason = ' '.join(str(d.get('reason') or '').split())
        if len(reason) < 5:
            raise ValidationError('Give the reason (at least a few words). It is saved with the change.')
        reason = reason[:200]
        getattr(self, 'do_' + action)(request, case, d, reason)
        return Response({'ok': True})

    def do_agent(self, request, case, d, reason):
        agent = Profile.objects.filter(pk=d.get('agent'), role=Role.CALLER, status=Profile.Status.ACTIVE).first()
        if not agent:
            raise ValidationError('Choose an active agent.')
        before = case.agent
        if before and before.pk == agent.pk:
            raise ValidationError('That agent already has this file.')
        case.agent = agent
        case.save(update_fields=['agent'])
        lead = case.lead
        lead.owner = agent
        lead.save(update_fields=['owner'])
        for p in {x for x in (before, agent) if x}:
            Notification.objects.create(recipient=p, text=f'{lead.name} ({case.file_no or case.case_id}) is now with {agent.full_name}', lead=lead)
        _log(request, case, f'Agent changed from {before.full_name if before else "none"} to {agent.full_name}', reason)

    def do_status(self, request, case, d, reason):
        new = d.get('status')
        if new not in CaseStatus.values:
            raise ValidationError('Choose a stage.')
        if new == case.status:
            raise ValidationError('The file is already at that stage.')
        old = case.get_status_display()
        case.status, case.status_since = new, timezone.now()
        case.closed_at = timezone.now() if new == CaseStatus.CLOSED else None
        case.save(update_fields=['status', 'status_since', 'closed_at'])
        _log(request, case, f'Stage moved from {old} to {case.get_status_display()}', reason)

    def do_details(self, request, case, d, reason):
        ret = ' '.join(str(d.get('return_type') or '').split())[:100]
        try:
            year = int(d.get('tax_year'))
        except (TypeError, ValueError):
            raise ValidationError('Enter the tax year.')
        if not 2015 <= year <= current_tax_year() + 1:
            raise ValidationError(f'The tax year must be between 2015 and {current_tax_year() + 1}.')
        if not ret:
            raise ValidationError('Enter the return type.')
        if ret == case.return_type and year == case.tax_year:
            raise ValidationError('Nothing changed.')
        was = f'{case.return_type}, {case.tax_year}'
        case.return_type, case.tax_year = ret, year
        case.save(update_fields=['return_type', 'tax_year'])
        _log(request, case, f'Return changed from {was} to {ret}, {year}', reason)

    def do_invoice(self, request, case, d, reason):
        inv = getattr(case, 'invoice', None)
        if not inv:
            raise ValidationError('This file has no invoice yet.')
        fee, discount = _money(d.get('fee'), 'fee'), _money(d.get('discount') or 0, 'discount')
        if discount > fee:
            raise ValidationError('The discount cannot be more than the fee.')
        if fee - discount < inv.paid:
            raise ValidationError(f'The new total would be less than the ${inv.paid:,.2f} already paid. Remove the wrong payment first.')
        was = f'fee ${inv.fee:,.2f}, discount ${inv.discount:,.2f}'
        inv.fee, inv.discount = fee, discount
        inv.save(update_fields=['fee', 'discount'])
        _log(request, case, f'Invoice {inv.number} changed from {was} to fee ${fee:,.2f}, discount ${discount:,.2f}', reason)

    def do_void_payment(self, request, case, d, reason):
        inv = getattr(case, 'invoice', None)
        pay = inv.payments.filter(pk=d.get('payment')).first() if inv else None
        if not pay:
            raise ValidationError('Choose one of this file’s payments.')
        if pay.external_id:
            raise ValidationError('This was a card payment recorded by Stripe. Refund it in Stripe instead of removing it here.')
        text = f'${pay.amount:,.2f} · {pay.method}'
        pay.delete()
        note = ''
        if case.status == CaseStatus.PAID and inv.balance > 0:
            case.status, case.status_since = CaseStatus.INVOICED, timezone.now()
            case.save(update_fields=['status', 'status_since'])
            note = ' (file moved back to Awaiting payment)'
        _log(request, case, f'Payment {text} removed from invoice {inv.number}{note}', reason)
