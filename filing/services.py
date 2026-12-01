from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Role
from accounts.roleperms import has
from visibility.rules import irs_mode
from audit import core as audit
from cases.models import CaseEvent, CaseStatus, RefundStatus
from cases.permissions import can_act_on_case
from work.models import Task
from work.notify import tell

from .models import IRS_STATUSES, METHODS, CaseFiling, ClientInformed

STATUS_KEYS = [k for k, _ in IRS_STATUSES]
LABEL = dict(IRS_STATUSES)


def has_state_return(case):
    return 'state' in (case.return_type or '').lower()


@transaction.atomic
def file_return(request, case, by, refund_status, paper, e_filed, copy_shared):
    """The CPA marks the return filed. Needs a verified signature (the case is at 'Signature verified')."""
    if case.status != CaseStatus.VERIFIED or not can_act_on_case(by, case):
        raise PermissionDenied('Only the assigned CPA can mark a return filed, once the signature is verified.')
    if refund_status not in RefundStatus.values:
        raise ValidationError('Pick the refund status.')
    if not (e_filed and copy_shared):
        raise ValidationError('Confirm that the return was submitted and that a copy was shared in the portal.')
    from securedata.ssnrule import require_ssn
    require_ssn(request, case, by, 'mark filed')
    now = timezone.now()
    method = METHODS[1] if paper else METHODS[0]
    CaseFiling.objects.create(case=case, filed_at=now, filed_by=by, method=method, fed_updated_at=now,
                              state_status='filed' if has_state_return(case) else None, state_updated_at=now if has_state_return(case) else None)
    case.status, case.status_since, case.refund_status = CaseStatus.FILED, now, refund_status
    case.save(update_fields=['status', 'status_since', 'refund_status'])
    CaseEvent.objects.create(case=case, kind='work', text='Filed on paper' if paper else 'E-filed with the IRS', by=by, at=now)
    Task.objects.filter(lead=case.lead, assignee=by, done=False).update(done=True, done_at=now)
    Task.objects.create(title=f'Inform the client: {case.lead.name} ({case.file_no or case.case_id})', role=Role.SUPPORT, lead=case.lead, due_at=now + timedelta(days=2))
    tell(f'{case.lead.name}’s return is filed · inform the client and close', case.lead, roles=[Role.SUPPORT, Role.OWNER], skip=by)
    from . import dues
    dues.auto_clear_on_filing(case, by)
    audit.record(request, 'filing.filed', f'Marked the return filed ({method})', case.case_id)


@transaction.atomic
def set_irs(request, case, by, part, status):
    """Record where the IRS (or the state) is with the return. The assigned CPA, Support and the Owner may."""
    allowed = by.role == Role.OWNER or (by.role == Role.CPA and case.exec_cpa_id == by.pk) or (by.role == Role.SUPPORT and has(by, 'mod.support'))
    if not allowed or irs_mode(by) != 'edit':
        raise PermissionDenied('Your role cannot update the IRS status.')
    filing = getattr(case, 'filing_record', None)
    if not filing:
        raise ValidationError('This return has not been filed yet.')
    if part not in ('fed', 'state') or status not in STATUS_KEYS:
        raise ValidationError('Pick a status.')
    if part == 'state' and not filing.state_status:
        raise ValidationError('This return has no state filing.')
    now = timezone.now()
    if part == 'fed':
        filing.fed_status, filing.fed_updated_at = status, now
    else:
        filing.state_status, filing.state_updated_at = status, now
    filing.save()
    where = 'Federal' if part == 'fed' else 'State'
    CaseEvent.objects.create(case=case, kind='work', text=f'{where} return: {LABEL[status]}', by=by, at=now)
    audit.record(request, 'filing.irs', f'{where} IRS status set to {LABEL[status]}', case.case_id, result='alert' if status == 'rejected' else 'ok')
    return filing


@transaction.atomic
def inform_client(request, case, by):
    """Support tells the client the return is filed, and the case closes."""
    allowed = by.role == Role.OWNER or (by.role == Role.SUPPORT and has(by, 'mod.support'))
    if not allowed or irs_mode(by) != 'edit' or case.status != CaseStatus.FILED:
        raise PermissionDenied('Only Support can inform the client, once the return is filed.')
    filing = case.filing_record
    if 'rejected' in (filing.fed_status, filing.state_status):
        raise ValidationError('The IRS or the state rejected this return. The CPA must fix and refile it before the client is told it is filed.')
    now = timezone.now()
    first = case.lead.name.split()[0]
    refund = dict(RefundStatus.choices).get(case.refund_status, '')
    try:
        send_mail('Your Taxpolis return is filed',
                  f'Hi {first},\n\nYour {case.tax_year} tax return was filed on {now:%B} {now.day}. {("Refund status: " + refund + ".") if refund else ""}\n\n'
                  'You can follow your refund on the IRS "Where’s My Refund?" page, and your copy of the return is in your client portal:\n'
                  f'{settings.PORTAL_URL}\n\nThank you for choosing Taxpolis.\n\nTeam Taxpolis', settings.DEFAULT_FROM_EMAIL, [case.lead.email], fail_silently=False)
        emailed = True
    except Exception:
        emailed = False
    ClientInformed.objects.create(filing=filing, at=now, by=by, emailed=emailed)
    case.status, case.status_since, case.closed_at = CaseStatus.CLOSED, now, now
    case.save(update_fields=['status', 'status_since', 'closed_at'])
    CaseEvent.objects.create(case=case, kind='close', text='Client informed; case closed' + ('' if emailed else ' (the email could not be sent)'), by=by, at=now)
    Task.objects.filter(lead=case.lead, role=Role.SUPPORT, done=False).update(done=True, done_at=now)
    tell(f'{case.lead.name} case closed', case.lead, roles=[Role.OWNER], skip=by)
    audit.record(request, 'filing.closed', 'Informed the client and closed the case', case.case_id)
    return emailed
