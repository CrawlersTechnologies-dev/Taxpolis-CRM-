from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from messaging import mailboxes, mailer
from django.db import transaction
from django.utils import timezone

from accounts.models import Profile, Role
from cases.models import CaseEvent, CaseStatus
from work.models import Notification, Task
from work.notify import tell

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


def _pay_link(value, by=None):
    """The link sent with an invoice: the one Billing pasted, else the Owner's default (Admin → Case rules), else none.
    When the Owner has locked the link, Billing's own link is ignored and the default always goes."""
    from cases.caserules import clean_pay_link, default_pay_link, rule
    if by is not None and by.role != Role.OWNER and rule('pay_link_locked'):
        return default_pay_link()
    return clean_pay_link(value) or default_pay_link()


def _min_fee(quote):
    """The CPA's minimum fee, or None when the Owner turned the minimum off (Admin → Case rules)."""
    from cases.caserules import rule
    return quote.fee_min if rule('min_fee_on') else None


@transaction.atomic
def share_invoice(case, discount, channel, by, pay_link=None, referral_discount=True):
    """Billing reviews the CPA's fee, applies an optional discount and sends the invoice to the client, with the payment link."""
    if case.status != CaseStatus.BILLING:
        raise ValueError('This case is not waiting for an invoice.')
    quote = getattr(case, 'quote', None)
    if not quote:
        raise ValueError('The CPA has not sent a fee yet.')
    discount = _amount(discount or 0, 'discount')
    if discount < 0 or discount >= quote.total_amount:
        raise ValueError('The discount must be less than the fee.')
    floor = _min_fee(quote)
    if floor is not None and quote.total_amount - discount < floor:  # the CPA's floor, checked here and not only on screen
        raise ValueError(f'Discount too big: the client would pay ${quote.total_amount - discount:,.2f}, below the minimum fee ${floor:,.2f}. '
                         f'The most you can take off is ${quote.total_amount - floor:,.2f}.')
    channel = channel if channel in ('Email + portal', 'WhatsApp + portal') else 'Email + portal'
    link = _pay_link(pay_link, by)
    # A referred friend gets a fixed amount off, on top of Billing's discount, unless Billing keeps it for later (the client's choice).
    friend = _friend_discount(case, quote.total_amount - discount) if referral_discount is not False else Decimal('0')
    if referral_discount is False and _friend_discount(case, quote.total_amount - discount):
        CaseEvent.objects.create(case=case, kind='payment', by=by, at=timezone.now(), text='Referral discount not applied on this invoice (kept for later)')
    invoice = Invoice.objects.create(case=case, number=Invoice.allocate_number(), fee=quote.total_amount, discount=discount + friend, friend_discount=friend,
                                     channel=channel, shared_by=by, pay_link=link)
    if friend:
        CaseEvent.objects.create(case=case, kind='payment', by=by, at=timezone.now(), text=f'Referral discount {money(friend)} applied (referred by {case.lead.referral.referrer.lead.name})')
    _move(case, CaseStatus.INVOICED, f'Invoice {invoice.number} sent by {channel}: {money(invoice.total)}' + (' · with payment link' if link else ''), by, 'invoice')
    Task.objects.filter(lead=case.lead, role=Role.BILLING, done=False).update(done=True, done_at=timezone.now())
    tell(f'Invoice sent to {case.lead.name}', case.lead, roles=[Role.OWNER], skip=by)
    return invoice


def set_pay_link(case, pay_link, by):
    """Billing changes (or adds) the payment link of an invoice already sent. The client sees the new link in the portal."""
    from cases.caserules import clean_pay_link, rule
    if by.role != Role.OWNER and rule('pay_link_locked'):
        raise ValueError('The Owner has locked the payment link. Ask them to change it in Admin → Case rules.')
    invoice = getattr(case, 'invoice', None)
    if not invoice or case.status != CaseStatus.INVOICED:
        raise ValueError('The payment link can be changed only while the invoice is waiting for payment.')
    link = clean_pay_link(pay_link)
    if link == invoice.pay_link:
        return invoice
    invoice.pay_link = link
    invoice.save(update_fields=['pay_link'])
    CaseEvent.objects.create(case=case, kind='invoice', by=by, at=timezone.now(),
                             text=f'Payment link {"changed" if link else "removed"} by {by.full_name}')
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
        ask_for_numbers(case)
        Task.objects.create(title=f'Confirm payment and assign CPA: {case.lead.name} ({case.file_no or case.case_id})',
                            role=Role.BILLING, lead=case.lead, due_at=timezone.now() + timedelta(days=1))
        tell(f'{case.lead.name} paid {invoice.number} · confirm and assign CPA', case.lead, roles=[Role.BILLING, Role.OWNER], skip=by)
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
    from portal.activity import record
    record('pay', invoice.case.lead, invoice.case, f'${amount:,.2f} · {CARD_METHOD}')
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
    Task.objects.filter(lead=case.lead, role=Role.BILLING, done=False).exclude(title__startswith='Collect SSN').update(done=True, done_at=timezone.now())
    Task.objects.create(title=f'File the return: {case.lead.name} ({case.file_no or case.case_id})', assignee=cpa, lead=case.lead,
                        due_at=timezone.now() + timedelta(days=3))
    Notification.objects.create(recipient=cpa, text=f'Payment confirmed. File the return for {case.lead.name} ({case.file_no or case.case_id})', lead=case.lead)
    tell(f'Payment confirmed for {case.lead.name} · {cpa.full_name} will file', case.lead, roles=[Role.OWNER], skip=by)
    return case


def email_client(invoice, reminder=False, by=None):
    """Email the invoice (or a reminder) to the client and note on the case whether it went. Never raises: the invoice is already saved."""
    case, lead = invoice.case, invoice.case.lead
    first = lead.name.split()[0]
    due = money(invoice.balance)
    if reminder:
        subject, intro = 'Reminder: your Taxpolis invoice', f'This is a reminder that your invoice {invoice.number} of {due} is still pending.'
    else:
        subject, intro = 'Your Taxpolis invoice is ready', f'Your invoice {invoice.number} for the {case.tax_year} tax return is ready. Amount due: {due}.'
    if invoice.pay_link:
        pay = f'You can pay here: {invoice.pay_link}\n\nYou can also see the invoice in your client portal: {settings.PORTAL_URL}\n'
    else:
        pay = f'Sign in to your client portal to see it: {settings.PORTAL_URL}\nOur billing team will share the payment options. '
    body = (f'Hi {first},\n\n{intro}\n\n{pay}'
            'Your CPA starts your return once payment is confirmed.\n\nTeam Taxpolis')
    try:
        mailer.staff_mail(by, subject, body, [lead.email])  # from the Billing person's own mailbox, so the client replies to them
        text, ok = ('Payment reminder emailed to the client' if reminder else f'Invoice {invoice.number} emailed to the client'), True
    except mailboxes.MailboxProblem as problem:
        text, ok = f'Email to the client not sent: {problem}', False
    except Exception:
        text, ok = 'Email to the client could not be sent. Contact them another way.', False
    CaseEvent.objects.create(case=case, kind='invoice', text=text, by=None, at=timezone.now())
    from messaging.models import ClientMessage  # kept on the client's timeline, so the portal's email list and the message archive show it
    ClientMessage.objects.create(lead=lead, channel='email', direction='out', subject=subject, body=body, template_name='invoice', delivery='sent' if ok else 'failed',
                                 error='' if ok else 'The email could not be sent.')
    return ok


def _lines_diff(old, new):
    """What Billing changed from the CPA's lines, in plain words."""
    out = []
    o = {l['svc']: l['amt'] for l in old}
    n = {l['svc']: l['amt'] for l in new}
    for svc, amt in n.items():
        if svc not in o:
            out.append(f'added “{svc}” ${amt:,.2f}')
        elif abs(o[svc] - amt) > 0.004:
            out.append(f'“{svc}” ${o[svc]:,.2f} → ${amt:,.2f}')
    for svc in o:
        if svc not in n:
            out.append(f'removed “{svc}”')
    return out


@transaction.atomic
def edit_client_copy(case, lines, note, from_refund, by):
    """Billing words the fee lines the client will see (for example "Taxpolis fee, deducted from refund"). The total can't change:
    the CPA's fee is the fee. The CPA's own lines are kept, and every edit is logged."""
    if case.status not in (CaseStatus.BILLING, CaseStatus.INVOICED):
        raise ValueError('The client version can be edited while the case is with Billing or waiting for payment.')
    quote = getattr(case, 'quote', None)
    if not quote:
        raise ValueError('The CPA has not sent a fee yet.')
    if not isinstance(lines, list) or not 1 <= len(lines) <= 12:
        raise ValueError('Give between 1 and 12 lines.')
    clean, total = [], Decimal('0')
    for l in lines:
        svc = str(l.get('svc', '')).strip()[:100]
        if not svc:
            raise ValueError('Each line needs a description.')
        amt = _amount(l.get('amt'), f'amount for {svc}')
        if amt <= 0:
            raise ValueError(f'The amount for {svc} must be more than zero.')
        clean.append({'svc': svc, 'amt': float(amt)})
        total += amt
    if total != quote.total_amount:
        raise ValueError(f'The lines add up to ${total:,.2f}, but the CPA\'s fee is ${quote.total_amount:,.2f}. The client version can reword and split the fee, not change it.')
    note = str(note or '').strip()[:300]
    changes = _lines_diff(quote.lines, clean)
    if (note != quote.client_note or bool(from_refund) != quote.from_refund) and not changes:
        changes = ['note or wording updated']
    if not changes and quote.client_lines is None and not note and not from_refund:
        raise ValueError('Nothing is different from the CPA’s version.')
    log = list(quote.client_log or [])
    log.insert(0, {'at': timezone.now().isoformat(), 'by': by.full_name, 'changes': changes or ['saved again']})
    quote.client_lines, quote.client_note, quote.from_refund = clean, note, bool(from_refund)
    quote.client_base, quote.client_log = quote.lines, log[:30]
    quote.save(update_fields=['client_lines', 'client_note', 'from_refund', 'client_base', 'client_log'])
    CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(), text='Client version of the fee edited by ' + by.full_name + ' · ' + '; '.join(changes[:3]))
    return quote


@transaction.atomic
def change_fee(case, new_fee, reason, by):
    """Billing changes the estimation fee after talking to the client (for example $676 to $650). It must stay inside the CPA's fee range, a reason is
    required, and the CPA is told. Before the invoice it changes the fee the invoice will use; after it, the invoice too, but only while nothing has been paid."""
    if case.status not in (CaseStatus.BILLING, CaseStatus.INVOICED):
        raise ValueError('The fee can be changed while the case is with Billing or waiting for payment.')
    from cases.caserules import rule
    if by.role == Role.BILLING and not rule('billing_fee_edit'):
        raise ValueError('The Owner has turned off fee changes by Billing. Ask the CPA or the Owner.')
    quote = getattr(case, 'quote', None)
    if not quote:
        raise ValueError('The CPA has not sent a fee yet.')
    new_fee = _amount(new_fee, 'fee')
    reason = str(reason or '').strip()[:300]
    if len(reason) < 5:
        raise ValueError('Say why the fee is changing (a few words). It is saved on the file.')
    if new_fee <= 0:
        raise ValueError('The fee must be more than zero.')
    floor = _min_fee(quote)
    if floor is not None and new_fee < floor:
        raise ValueError(f'That is below the minimum fee ${floor:,.2f} the CPA set.')
    if quote.fee_max is not None and new_fee > quote.fee_max:
        raise ValueError(f'That is above the maximum fee ${quote.fee_max:,.2f} the CPA set.')
    old = quote.total_amount
    if new_fee == old:
        raise ValueError('That is the same as the current fee.')
    invoice = Invoice.objects.select_for_update().filter(case=case).first()
    if invoice:
        if invoice.paid > 0:
            raise ValueError('A payment was already recorded, so the fee can’t be changed. Ask the Owner.')
        if invoice.discount >= new_fee or new_fee - invoice.discount < (floor or Decimal('1')):
            raise ValueError(f'The invoice has a discount of ${invoice.discount:,.2f}, which is too much for a fee of ${new_fee:,.2f}. Ask the Owner to adjust the invoice.')
        invoice.fee = new_fee
        invoice.save(update_fields=['fee'])
    lines = [dict(l) for l in quote.lines]
    lines[-1]['amt'] = float(Decimal(str(lines[-1]['amt'])) + (new_fee - old))  # the difference goes on the last line, so the CPA's other lines stay
    if lines[-1]['amt'] <= 0:
        raise ValueError('That change would take the last fee line to zero. Edit the lines instead.')
    quote.lines, quote.total_amount = lines, new_fee
    quote.client_lines, quote.client_note, quote.from_refund, quote.client_base = None, '', False, None  # the client version was for the old total
    quote.save()
    est = case.estimates.order_by('-version').first()
    if est:
        est.fee = new_fee
        est.save(update_fields=['fee'])
    CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(), text=f'Fee changed from ${old:,.2f} to ${new_fee:,.2f} by {by.full_name} · {reason}')
    for who in {case.review_cpa, case.exec_cpa} - {None}:
        Notification.objects.create(recipient=who, text=f'Billing changed the fee for {case.lead.name}: ${old:,.2f} to ${new_fee:,.2f} · {reason}', lead=case.lead)
    return quote


@transaction.atomic
def reset_client_copy(case, by):
    quote = getattr(case, 'quote', None)
    if not quote or quote.client_lines is None:
        raise ValueError('There is no client version to remove.')
    log = list(quote.client_log or [])
    log.insert(0, {'at': timezone.now().isoformat(), 'by': by.full_name, 'changes': ['went back to the CPA version']})
    quote.client_lines, quote.client_note, quote.from_refund, quote.client_base, quote.client_log = None, '', False, None, log[:30]
    quote.save(update_fields=['client_lines', 'client_note', 'from_refund', 'client_base', 'client_log'])
    CaseEvent.objects.create(case=case, kind='quote', by=by, at=timezone.now(), text='Client version removed; the client sees the CPA version (' + by.full_name + ')')
    return quote


def ask_for_numbers(case, role=Role.BILLING):
    """The family's SSN / ITIN numbers and the US address are collected by the agent first. If they are still missing after payment, Billing is asked;
    if they are still missing when the file reaches Support (signing), Support is asked."""
    from questionnaire import services as q
    st = q.family_for(case)
    if st['complete'] or Task.objects.filter(lead=case.lead, done=False, role=role, title__startswith=q.COLLECT_TASK).exists():
        return
    Task.objects.create(title=f'{q.COLLECT_TASK}{case.lead.name} ({st["have"]} of {st["need"]} numbers{"" if st["us_address"] else ", US address missing"})', role=role,
                        lead=case.lead, due_at=timezone.now() + timedelta(days=2))


def _friend_discount(case, payable):
    """The referral discount for a referred friend's first invoice, never more than leaves $1 to pay."""
    from .refmodel import friend_off_for
    off = friend_off_for(case.lead)
    return max(Decimal('0'), min(off, payable - Decimal('1'))) if off else Decimal('0')
