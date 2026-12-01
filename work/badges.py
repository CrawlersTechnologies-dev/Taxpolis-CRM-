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


def _referral_earned():
    from billing.refmodel import by_referrer, priced
    return sum(1 for refs in by_referrer().values() for p in priced(refs).values() if p['state'] == 'earned')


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
    elif role == Role.BILLING or is_owner:
        out['billing'] = Case.objects.filter(status__in=[CaseStatus.BILLING, CaseStatus.PAID]).count()
        if role == Role.BILLING:
            out['cases'] = out['billing']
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

    from compliance.permissions import can_manage
    if can_manage(me):
        out['callreview'] = _call_review_open()

    reds = {'tickets', 'leads', 'dialer', 'irsdues', 'inbox', 'callreview'}
    return {k: [v, RED if k in reds else ''] for k, v in out.items() if v}
