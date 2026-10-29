from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from cases.models import CaseEvent, CaseStatus
from work.models import Notification, Task

from .models import METHODS, Invoice, Payment


def money(v):
    return f'${v:,.2f}'


def _amount(value, what):
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f'Enter a valid {what}.')


def _move(case, status, text, by, kind):
    case.status = status
    case.status_since = timezone.now()
    case.save(update_fields=['status', 'status_since'])
    CaseEvent.objects.create(case=case, kind=kind, text=text, by=by, at=timezone.now())


@transaction.atomic
def share_invoice(case, discount, channel, by):
    """Billing reviews the CPA's fee, applies an optional discount and sends the invoice to the client."""
    if case.status != CaseStatus.BILLING:
        raise ValueError('This case is not waiting for an invoice.')
    quote = getattr(case, 'quote', None)
    if not quote:
        raise ValueError('The CPA has not sent a fee yet.')
    discount = _amount(discount or 0, 'discount')
    if discount < 0 or discount >= quote.total_amount:
        raise ValueError('The discount must be less than the fee.')
    channel = channel if channel in ('Email + portal', 'WhatsApp + portal') else 'Email + portal'
    invoice = Invoice.objects.create(case=case, number=Invoice.allocate_number(), fee=quote.total_amount, discount=discount,
                                     channel=channel, shared_by=by)
    _move(case, CaseStatus.INVOICED, f'Invoice {invoice.number} sent by {channel}: {money(invoice.total)}', by, 'invoice')
    Task.objects.filter(lead=case.lead, role=Role.BILLING, done=False).update(done=True, done_at=timezone.now())
    return invoice


@transaction.atomic
def record_payment(case, amount, method, by):
    """Billing records money received. When the balance reaches zero the case moves to 'Payment received'."""
    invoice = Invoice.objects.select_for_update().filter(case=case).first()
    if not invoice or case.status != CaseStatus.INVOICED:
        raise ValueError('This case is not waiting for payment.')
    amount = _amount(amount, 'amount')
    if method not in METHODS:
        raise ValueError('Pick a payment method.')
    if amount <= 0:
        raise ValueError('Enter an amount.')
    if amount > invoice.balance:
        raise ValueError(f'That is more than the balance of {money(invoice.balance)}.')
    Payment.objects.create(invoice=invoice, amount=amount, method=method, by=by)
    if invoice.balance <= 0:
        _move(case, CaseStatus.PAID, f'Paid in full: {money(amount)} · {method}', by, 'payment')
        Task.objects.create(title=f'Confirm payment and assign CPA: {case.lead.name} ({case.file_no or case.case_id})',
                            role=Role.BILLING, lead=case.lead, due_at=timezone.now() + timedelta(days=1))
    else:
        CaseEvent.objects.create(case=case, kind='payment', text=f'Partial payment: {money(amount)} · {method}', by=by, at=timezone.now())
    return invoice


@transaction.atomic
def remind(case, by):
    invoice = getattr(case, 'invoice', None)
    if not invoice or case.status != CaseStatus.INVOICED:
        raise ValueError('There is no unpaid invoice to remind about.')
    invoice.reminders += 1
    invoice.last_reminder_at = timezone.now()
    invoice.save(update_fields=['reminders', 'last_reminder_at'])
    CaseEvent.objects.create(case=case, kind='invoice', text='Payment reminder sent', by=by, at=timezone.now())
    return invoice


@transaction.atomic
def confirm_payment(case, cpa, by):
    """Billing confirms the money arrived and hands the file to the CPA who will file it."""
    if case.status != CaseStatus.PAID:
        raise ValueError('There is no payment to confirm on this case.')
    if not isinstance(cpa, Profile) or cpa.role != Role.CPA or not cpa.can_sign_in:
        raise ValueError('Pick a CPA to file this return.')
    case.exec_cpa = cpa
    case.save(update_fields=['exec_cpa'])
    _move(case, CaseStatus.IN_PROGRESS, f'Payment confirmed; assigned to {cpa.full_name} for filing', by, 'work')
    Task.objects.filter(lead=case.lead, role=Role.BILLING, done=False).update(done=True, done_at=timezone.now())
    Task.objects.create(title=f'File the return: {case.lead.name} ({case.file_no or case.case_id})', assignee=cpa, lead=case.lead,
                        due_at=timezone.now() + timedelta(days=3))
    Notification.objects.create(recipient=cpa, text=f'Payment confirmed. File the return for {case.lead.name} ({case.file_no or case.case_id})', lead=case.lead)
    return case
