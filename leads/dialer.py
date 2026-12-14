"""The agent's Dialer (a call queue with one-tap outcomes), Analytics from those calls, and the agent's Referrals page.

There is no telephone system connected yet: the agent rings from their own phone (the number is a tap-to-call link) and logs the outcome here.
Leads that have not agreed to calls, or are marked Do not call, never appear in the queue."""
from collections import Counter
from datetime import timedelta, timezone as dt_timezone

from django.db.models import Case, F, IntegerField, Prefetch, Q, Value, When
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from accounts import phones
from accounts.models import Profile, Role
from audit import core as audit

from . import services
from .models import Lead, LeadCall
from .permissions import ALL, can, scope, visible_leads
from .serializers import untouched

OUTCOMES = [('interested', 'Interested'), ('callback', 'Call back'), ('no_answer', 'No answer'), ('not_interested', 'Not interested'), ('wrong', 'Wrong number'), ('dnc', 'Do not call')]
OUTCOME_KEYS = [k for k, _ in OUTCOMES]
CONNECTED = ('interested', 'callback', 'not_interested')
QUEUE_LIMIT = 100  # the next calls shown at once; the counts still cover the whole queue
QUEUE_SETS = [('new', 'New'), ('no_answer', 'No answer'), ('callback', 'Call back'), ('interested', 'Interested')]
SET_KEYS = [k for k, _ in QUEUE_SETS]


def need_call(user):
    if not can(user, 'call'):
        raise PermissionDenied('Your role can’t use the dialer.')


def _base(user):
    # A lead that already has a case is worked from Cases, not called from here (as in the prototype).
    return visible_leads(user, Lead.objects.filter(consent_call=True, case__isnull=True).exclude(status='dnc').exclude(owner__isnull=True))


def chosen_sets(value):
    """The lists the agent dials, e.g. "new,callback" (the prototype's "Dial only these leads"). Anything unknown, or nothing, means all four."""
    picked = [k for k in str(value or '').split(',') if k in SET_KEYS]
    return picked or list(SET_KEYS)


def queue(user, chosen, now):
    """The next calls, in order: call-backs that are due, then new, call-back, no-answer, interested. The database picks the first QUEUE_LIMIT, and only
    those leads' calls are loaded, so a long list doesn't make this slow."""
    rank = Case(When(status='callback', callback_at__lte=now, then=Value(0)), When(status='new', then=Value(1)), When(status='callback', then=Value(2)),
                When(status='no_answer', then=Value(3)), default=Value(4), output_field=IntegerField())
    qs = (_base(user).filter(status__in=chosen).annotate(_rank=rank)
          .order_by('_rank', F('callback_at').asc(nulls_first=True), 'created_at', 'id')
          .select_related('source', 'case').prefetch_related(Prefetch('calls', queryset=LeadCall.objects.select_related('by').order_by('-at', '-id'))))[:QUEUE_LIMIT]
    # What the agent may do from the Dialer's lead panel. The queue only holds leads this person may see, that are assigned and not on
    # do-not-call, so the answer is the same for every row (worked out once, not per lead).
    may = {a: can(user, a) for a in ('link', 'reshare', 'to_process', 'message')}
    rows = []
    for l in qs:
        calls = list(l.calls.all())
        last = calls[0] if calls else None
        due = l.status == 'callback' and l.callback_at and l.callback_at <= now
        rows.append({'lead_id': l.lead_id, 'name': l.name, 'phone': phones.shown(l.phone), 'alt_phone': phones.shown(l.alt_phone), 'state': l.state, 'visa': l.visa,
                     'status': l.status, 'status_label': l.get_status_display(), 'callback_at': l.callback_at, 'due': bool(due), 'notes': l.notes[:300],
                     'created_at': l.created_at, 'calls': len(calls), 'consent_wa': l.consent_whatsapp, 'untouched': untouched(l, now),
                     'case_id': getattr(getattr(l, 'case', None), 'id', None), 'can': may,
                     'last_calls': [{'outcome': c.get_outcome_display(), 'minutes': c.minutes, 'at': c.at} for c in calls[:3]],
                     'last_call': {'outcome': last.get_outcome_display(), 'notes': last.notes, 'at': last.at, 'by': last.by.full_name if last.by else ''} if last else None})
    return rows


class DialerView(APIView):
    def get(self, request):
        need_call(request.user)
        chosen = chosen_sets(request.query_params.get('set'))
        now = timezone.now()
        counts = Counter(_base(request.user).filter(status__in=SET_KEYS).values_list('status', flat=True))
        counts['all'] = sum(counts.values())
        start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        today = LeadCall.objects.filter(by=request.user, at__gte=start)
        return Response({'queue': queue(request.user, chosen, now), 'queue_total': sum(counts.get(k, 0) for k in chosen), 'chosen': chosen, 'counts': dict(counts), 'sets': [{'key': k, 'label': l} for k, l in QUEUE_SETS],
                         'outcomes': [{'key': k, 'label': l} for k, l in OUTCOMES], 'today': today.count(),
                         'recent': [{'name': c.lead.name, 'lead_id': c.lead.lead_id, 'outcome': c.get_outcome_display(), 'minutes': c.minutes, 'at': c.at}
                                    for c in LeadCall.objects.filter(by=request.user).select_related('lead').order_by('-at', '-id')[:8]],
                         'stats': {'calls': today.count(), 'connected': today.filter(outcome__in=CONNECTED).count(), 'minutes': sum(today.values_list('minutes', flat=True)),
                                   'callbacks': _base(request.user).filter(status='callback').count()}})

    def post(self, request):
        need_call(request.user)
        lead = _base(request.user).filter(lead_id=str(request.data.get('lead', '')).upper()).first()
        if not lead or not can(request.user, 'call', lead):
            raise ValidationError('That lead can’t be called by you right now.')
        outcome = request.data.get('outcome')
        if outcome not in OUTCOME_KEYS:
            raise ValidationError('Pick the outcome of the call.')
        notes = str(request.data.get('notes', '')).strip()[:1000]
        try:
            minutes = max(0, min(int(request.data.get('minutes') or 0), 240))
        except (TypeError, ValueError):
            minutes = 0
        cb = None
        if outcome == 'callback':
            from django.utils.dateparse import parse_datetime
            cb = parse_datetime(str(request.data.get('callback_at') or ''))
            if not cb or cb <= timezone.now():
                raise ValidationError('Choose a call-back time in the future.')
            if timezone.is_naive(cb):
                cb = timezone.make_aware(cb, dt_timezone.utc)
        LeadCall.objects.create(lead=lead, by=request.user, outcome=outcome, minutes=minutes, notes=notes)
        services.set_status(lead, request.user, outcome, cb, notes)
        audit.record(request, 'lead.call', f'Logged a call: {dict(OUTCOMES)[outcome]}', f'{lead.lead_id} · {lead.name}')
        return Response({'ok': True}, status=http.HTTP_201_CREATED)


# ---- Analytics ----

RANGES = {'1': 1, '7': 7, '30': 30, 'all': None}  # '1' is today (since local midnight)


class AnalyticsView(APIView):
    def get(self, request):
        need_call(request.user)
        rng = request.query_params.get('range', '7')
        rng = rng if rng in RANGES else '7'
        now = timezone.now()
        since = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0) if rng == '1' else (now - timedelta(days=RANGES[rng]) if RANGES[rng] else None)
        all_scope = scope(request.user) == ALL
        agent = None
        if all_scope and request.query_params.get('agent'):
            agent = Profile.objects.filter(pk=request.query_params['agent'], role=Role.CALLER).first()
        calls = LeadCall.objects.select_related('lead', 'by')
        leads = visible_leads(request.user, Lead.objects.all())
        if not all_scope:
            calls = calls.filter(by=request.user)
        elif agent:
            calls, leads = calls.filter(by=agent), leads.filter(owner=agent)
        if since:
            calls, leads = calls.filter(at__gte=since), leads.filter(created_at__gte=since)
        calls = list(calls)
        outcomes = Counter(c.outcome for c in calls)
        days = Counter(c.at.astimezone(timezone.get_current_timezone()).date() for c in calls)
        span = RANGES[rng] or 30
        per_day = [{'date': d, 'n': days.get(d, 0)} for d in (timezone.localdate() - timedelta(days=i) for i in range(min(span, 30) - 1, -1, -1))]
        funnel = Counter(leads.values_list('status', flat=True))
        from cases.models import Case
        cases = Case.objects.filter(lead__in=leads)
        handled = {c.lead_id for c in calls}
        pipeline = [('Leads assigned', leads.count()), ('Contacted', len(handled)), ('Interested', funnel['interested'] + funnel['client']), ('Link shared', cases.count()),
                    ('Sent to Process', cases.exclude(status__in=['link_shared', 'resubmission']).count())]
        out = {'range': rng, 'all_scope': all_scope, 'agent': agent.pk if agent else None,
               'kpis': {'calls': len(calls), 'connected': sum(outcomes[k] for k in CONNECTED), 'interested': outcomes['interested'], 'minutes': sum(c.minutes for c in calls),
                        'leads': leads.count(), 'clients': funnel['client'], 'handled': len(handled), 'links': cases.count()},
               'pipeline': [{'label': l, 'n': n} for l, n in pipeline],
               'per_day': per_day, 'outcomes': [{'key': k, 'label': l, 'n': outcomes[k]} for k, l in OUTCOMES],
               'funnel': [{'key': k, 'label': dict(Lead._meta.get_field('status').choices)[k], 'n': funnel[k]} for k in ('new', 'no_answer', 'callback', 'interested', 'not_interested', 'wrong', 'dnc', 'client')],
               'recent': [{'at': c.at, 'lead_id': c.lead.lead_id, 'name': c.lead.name, 'outcome': c.get_outcome_display(), 'minutes': c.minutes, 'by': c.by.full_name if c.by else '', 'notes': c.notes}
                          for c in sorted(calls, key=lambda c: c.at, reverse=True)[:15]]}
        if all_scope:
            per = []
            for p in Profile.objects.filter(role=Role.CALLER, status='active').order_by('full_name'):
                mine = [c for c in calls if c.by_id == p.pk]
                got = Counter(c.outcome for c in mine)
                per.append({'id': p.pk, 'name': p.full_name, 'calls': len(mine), 'connected': sum(got[k] for k in CONNECTED), 'interested': got['interested'], 'minutes': sum(c.minutes for c in mine)})
            out['agents'] = per
        return Response(out)


# ---- the agent's Referrals page ----

ASK_CHANNELS = ('WhatsApp', 'Email', 'SMS', 'Phone call')


class AgentReferralAskView(APIView):
    """The agent records that they asked a client to refer friends. The ask itself is sent by the agent (WhatsApp, email, SMS or a call)."""

    def post(self, request):
        from billing.models import ReferralAsk
        from cases.models import Case
        if not can(request.user, 'view') and request.user.role != Role.OWNER:
            raise PermissionDenied('Your role can’t do this.')
        case = Case.objects.filter(case_id=str(request.data.get('case', '')).upper()).exclude(ref_code='').first()
        if scope(request.user) != ALL and case and case.agent_id != request.user.pk:
            case = None
        if not case:
            raise ValidationError('That client is not one of yours.')
        channel = request.data.get('channel')
        if channel not in ASK_CHANNELS:
            raise ValidationError('Choose how you asked.')
        ReferralAsk.objects.create(case=case, by=request.user, channel=channel)
        audit.record(request, 'referral.ask', f'Asked a client to refer friends ({channel})', f'{case.case_id} · {case.lead.name}')
        return Response({'ok': True}, status=http.HTTP_201_CREATED)

class ReferralLinkOpenedView(APIView):
    """Public: the sign-up page tells us a referral link was opened (once per browser visit). Always answers 204,
    so it can't be used to test which codes exist. Limited to 120 a hour per address."""
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'ref_open'

    def post(self, request):
        from billing.models import ReferralOpen
        from cases.models import Case
        code = str(request.data.get('code', '')).strip()[:30]
        case = Case.objects.filter(ref_code__iexact=code).only('pk').first() if code else None
        if case:
            ReferralOpen.objects.create(case=case)
        return Response(status=http.HTTP_204_NO_CONTENT)


WON = ('paid', 'in_progress', 'esign', 'verified', 'filed', 'closed')


class AgentReferralsView(APIView):
    """Clients to ask for referrals: their link, when they were last asked (and how often the link was opened since),
    how many friends signed up through it and how many became paying clients. Plus the friends I added by hand,
    the referred leads and a leaderboard of every agent (names and counts only)."""

    def get(self, request):
        from django.conf import settings
        from billing.models import Referral, ReferralAsk, ReferralOpen
        from cases.models import Case
        if not can(request.user, 'view') and request.user.role != Role.OWNER:
            raise PermissionDenied('Your role can’t open this page.')
        everyone = scope(request.user) == ALL
        cases = Case.objects.filter(status__in=WON).exclude(ref_code='').select_related('lead')  # clients who have paid
        if not everyone:
            cases = cases.filter(agent=request.user)
        cases = list(cases.order_by('-created_at')[:300])
        ids = [c.pk for c in cases]
        won = lambda r: getattr(r.lead, 'case', None) and r.lead.case.status in WON
        status_of = lambda r: r.lead.case.get_status_display() if getattr(r.lead, 'case', None) else r.lead.get_status_display()

        all_refs = list(Referral.objects.select_related('lead', 'lead__case', 'lead__owner', 'referrer__lead', 'added_by').order_by('-created_at'))
        refs = [r for r in all_refs if r.referrer_id in ids]  # friends of the clients on this page
        by_case = {}
        for r in refs:
            by_case.setdefault(r.referrer_id, []).append(r)

        asks = list(ReferralAsk.objects.filter(case_id__in=ids).select_related('by'))  # newest first
        last = {}
        for a in asks:
            last.setdefault(a.case_id, a)
        opens = list(ReferralOpen.objects.filter(case_id__in=ids).values_list('case_id', 'at'))
        since = lambda cid: sum(1 for c, at in opens if c == cid and at >= last[cid].at)

        # Leaderboard: every active agent, with the links they sent, friends credited to them and those who became clients.
        board = {p.pk: {'id': p.pk, 'name': p.full_name, 'asks': 0, 'friends': 0, 'won': 0, 'me': p.pk == request.user.pk}
                 for p in Profile.objects.filter(role=Role.CALLER, status='active').order_by('full_name')}
        for a in ReferralAsk.objects.filter(by_id__in=board).values_list('by_id', flat=True):
            board[a]['asks'] += 1
        for r in all_refs:
            a = r.lead.owner or r.added_by
            if a and a.pk in board:
                board[a.pk]['friends'] += 1
                board[a.pk]['won'] += 1 if won(r) else 0

        mine = [r for r in all_refs if r.added_by_id == request.user.pk]
        shown = all_refs if everyone else refs
        return Response({
            'all': everyone,
            'added': [{'name': r.lead.name, 'lead_id': r.lead.lead_id, 'phone': phones.shown(r.lead.phone), 'email': r.lead.email,
                       'by': r.referrer.lead.name, 'via': r.via, 'at': r.created_at, 'agent': r.lead.owner.full_name if r.lead.owner else '',
                       'status': status_of(r), 'won': bool(won(r))} for r in mine[:50]],
            'referred': [{'name': r.lead.name, 'lead_id': r.lead.lead_id, 'by': r.referrer.lead.name, 'agent': r.lead.owner.full_name if r.lead.owner else '',
                          'at': r.created_at, 'status': status_of(r)} for r in shown[:50]],
            'by_agent': sorted(board.values(), key=lambda x: (-x['friends'], -x['asks'], x['name'])),
            'kpis': {'asks': len(asks), 'opens': len(opens), 'friends': len(refs), 'won': sum(1 for r in refs if won(r)), 'clients': len(cases)},
            'clients': [{'case_id': c.case_id, 'name': c.lead.name, 'code': c.ref_code, 'link': f'{settings.PORTAL_URL}/?ref={c.ref_code}', 'status': c.get_status_display(),
                         'last_asked': {'at': last[c.pk].at, 'channel': last[c.pk].channel, 'by': last[c.pk].by.full_name if last[c.pk].by else '',
                                        'opens': since(c.pk)} if c.pk in last else None,
                         'friends': len(by_case.get(c.pk, [])), 'won': sum(1 for r in by_case.get(c.pk, []) if won(r))} for c in cases]})
