from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from cases.models import CaseEvent, CaseStatus
from work.models import Notification, Task

from .models import CARD_METHOD, METHODS, Invoice, Payment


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
    if quote.fee_min is not None and quote.total_amount - discount < quote.fee_min:  # the CPA's floor, checked here and not only on screen
        raise ValueError(f'Discount too big: the client would pay ${quote.total_amount - discount:,.2f}, below the minimum fee ${quote.fee_min:,.2f}. '
                         f'The most you can take off is ${quote.total_amount - quote.fee_min:,.2f}.')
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
    return _record(case, invoice, amount, method, by)


def _record(case, invoice, amount, method, by, external_id=None):
    if amount <= 0:
        raise ValueError('Enter an amount.')
    if amount > invoice.balance:
        raise ValueError(f'That is more than the balance of {money(invoice.balance)}.')
    Payment.objects.create(invoice=invoice, amount=amount, method=method, by=by, external_id=external_id)
    if invoice.balance <= 0:
        _move(case, CaseStatus.PAID, f'Paid in full: {money(amount)} · {method}', by, 'payment')
        Task.objects.create(title=f'Confirm payment and assign CPA: {case.lead.name} ({case.file_no or case.case_id})',
                            role=Role.BILLING, lead=case.lead, due_at=timezone.now() + timedelta(days=1))
    else:
        CaseEvent.objects.create(case=case, kind='payment', text=f'Partial payment: {money(amount)} · {method}', by=by, at=timezone.now())
    return invoice


@transaction.atomic
def record_card_payment(invoice_number, amount, session_id):
    """Stripe says the client paid. Records it once (a repeated notice changes nothing). Returns a short result word."""
    invoice = Invoice.objects.select_for_update().filter(number=invoice_number).select_related('case__lead').first()
    if not invoice:
        return 'unknown invoice'
    if Payment.objects.filter(external_id=session_id).exists():
        return 'already recorded'
    if invoice.case.status != CaseStatus.INVOICED or amount > invoice.balance:
        return 'needs a person'  # paid twice, or after the invoice was settled: Billing must look at it in Stripe
    _record(invoice.case, invoice, amount, CARD_METHOD, None, external_id=session_id)
    return 'recorded'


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


def email_client(invoice, reminder=False):
    """Email the invoice (or a reminder) to the client and note on the case whether it went. Never raises: the invoice is already saved."""
    case, lead = invoice.case, invoice.case.lead
    first = lead.name.split()[0]
    due = money(invoice.balance)
    if reminder:
        subject, intro = 'Reminder: your Taxpolis invoice', f'This is a reminder that your invoice {invoice.number} of {due} is still pending.'
    else:
        subject, intro = 'Your Taxpolis invoice is ready', f'Your invoice {invoice.number} for the {case.tax_year} tax return is ready. Amount due: {due}.'
    body = (f'Hi {first},\n\n{intro}\n\nSign in to your client portal to see it: {settings.PORTAL_URL}\n'
            'Our billing team will share the payment options. Your CPA starts your return once payment is confirmed.\n\nTeam Taxpolis')
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [lead.email], fail_silently=False)
        text, ok = ('Payment reminder emailed to the client' if reminder else f'Invoice {invoice.number} emailed to the client'), True
    except Exception:
        text, ok = 'Email to the client could not be sent. Contact them another way.', False
    CaseEvent.objects.create(case=case, kind='invoice', text=text, by=None, at=timezone.now())
    return ok
