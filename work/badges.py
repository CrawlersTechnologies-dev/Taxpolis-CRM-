"""The small counters on sidebar items (the prototype's badge()), for the screens that had none.

Each counter is how many things are waiting for this person on that screen. Only counters above zero are sent.
"""
from django.core.cache import cache
from django.db.models import Q

from accounts.models import Role
from cases.models import Case, CaseStatus, STATUS_STAGE_OWNER

RED = 'red'


def _stage(team):
    return [s for s, owner in STATUS_STAGE_OWNER.items() if owner == team]


def _cpa_waiting(me):
    """Files waiting for this CPA: to quote (theirs, or with no CPA at all) and to file."""
    return Case.objects.filter(
        Q(status=CaseStatus.CPA_REVIEW, review_cpa=me) | Q(status=CaseStatus.CPA_REVIEW, review_cpa__isnull=True)
        | Q(status__in=[CaseStatus.IN_PROGRESS, CaseStatus.VERIFIED], exec_cpa=me))


def _call_review_open():
    """Flagged emails and call notes nobody has judged yet. Cached a minute: scanning them is not cheap."""
    from compliance import scan
    from compliance.review import items
    n = cache.get('badge-callreview-open')
    if n is None:
        n = sum(1 for i in items(scan.rules()) if i['state'] == 'open')
        cache.set('badge-callreview-open', n, 60)
    return n


def _breaks_over_allowance():
    """People whose extra break time this month is past their allowance (the rows with a penalty on Breaks).
    Cached a minute: it adds up every employee's month."""
    n = cache.get('badge-hrbreak-over')
    if n is None:
        from django.utils import timezone
        from hr import calc
        from hr.models import BreakPolicy, Employee
        policy = BreakPolicy.get()
        people = list(Employee.objects.select_related('profile'))
        now = timezone.now()
        calc.close_stale(now)
        rows = calc.month_rows_bulk(people, calc.current_month(now))
        n = sum(1 for e in people if calc.break_month(e, now=now, policy=policy, rows=rows[e.profile_id], stale_closed=True)['beyond'] > 0)
        cache.set('badge-hrbreak-over', n, 60)
    return n


def _referral_earned():
    from billing.refmodel import by_referrer, priced, rule
    current = rule()  # read once, not once per referrer
    return sum(1 for refs in by_referrer().values() for p in priced(refs, current).values() if p['state'] == 'earned')


def more_badges(me):
    """{screen: [count, 'red' or '']} for everything the older counters didn't cover."""
    from filing.models import IrsDues
    from messaging.models import ClientMessage, StrayMessage
    from tickets.models import Ticket

    role = me.role
    out = {}
    is_owner = role == Role.OWNER

    # Files waiting on this person's team.
    if role == Role.PROCESS:
        out['cases'] = Case.objects.filter(status=CaseStatus.SUBMITTED).count()
        out['leads'] = out['cases']  # Process's Leads screen: files the agents just moved to Process
    elif role == Role.BILLING or is_owner:
        out['billing'] = Case.objects.filter(status__in=[CaseStatus.BILLING, CaseStatus.PAID]).count()
        if role == Role.BILLING:
            out['cases'] = out['billing']
            out['leads'] = [Case.objects.filter(status=CaseStatus.BILLING).count(), RED]  # new from the CPA, invoice not sent yet
    if role == Role.CPA or is_owner:
        qs = _cpa_waiting(me) if role == Role.CPA else Case.objects.filter(status__in=_stage('cpa'))
        out['cpadesk'] = qs.count()
        if role == Role.CPA:
            out['cases'] = out['cpadesk']
            out['cpaleads'] = Case.objects.filter(status=CaseStatus.CPA_REVIEW).filter(Q(review_cpa=me) | Q(review_cpa__isnull=True)).count()
    if role in (Role.SUPPORT, Role.OWNER):
        out['esign'] = Case.objects.filter(status=CaseStatus.ESIGN).count()
        if role == Role.SUPPORT:
            out['cases'] = Case.objects.filter(status__in=_stage('support')).count()
        open_tickets = Ticket.objects.filter(status=Ticket.Status.OPEN)
        out['tickets'] = open_tickets.count()
        if role == Role.SUPPORT:
            out['leads'] = open_tickets.count()
            out['dialer'] = open_tickets.filter(contacted_at__isnull=True).count()
        out['irsdues'] = IrsDues.objects.filter(status='open', case__status__in=[CaseStatus.FILED, CaseStatus.CLOSED]).count()
        out['inbox'] = (StrayMessage.objects.filter(seen=False).count()
                        + ClientMessage.objects.filter(channel='whatsapp', direction='in', seen=False).count())
    if role in (Role.BILLING, Role.OWNER):
        out['refpay'] = _referral_earned()

    # Messages from clients nobody has opened yet.
    if role in (Role.CALLER, Role.PROCESS, Role.BILLING, Role.SUPPORT, Role.OWNER):
        unseen = ClientMessage.objects.filter(direction='in', seen=False)
        out['comms'] = (unseen.filter(lead__owner=me) if role == Role.CALLER else unseen).count()

    if role in (Role.HR, Role.OWNER):
        from hr.models import LeaveRequest
        out['leave'] = LeaveRequest.objects.filter(status='pending').count()

    from accounts.roleperms import has
    if has(me, 'mod.hrmgr'):
        out['hrbreak'] = _breaks_over_allowance()

    # HR and Compliance only look at in-house tickets (they never work them), so their
    # counter is every open ticket their In-house tickets page shows them.
    if role in (Role.HR, Role.COMPLIANCE):
        from django.utils import timezone
        from inhouse.services import visible
        todo = visible(me).exclude(status='resolved')
        n = todo.count()
        if n:
            out['inhouse'] = [n, RED if todo.filter(due_at__lt=timezone.now()).exists() else '']

    from compliance.permissions import can_manage
    if can_manage(me):
        out['callreview'] = _call_review_open()

    reds = {'tickets', 'leads', 'dialer', 'irsdues', 'inbox', 'callreview', 'hrbreak'}
    # A value that is already [count, colour] keeps its own colour.
    return {k: v if isinstance(v, list) else [v, RED if k in reds else ''] for k, v in out.items() if v}
