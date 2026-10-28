"""Agent activity and the Compliance overview. Everything is worked out from the other Compliance screens and the live tables."""
from datetime import timedelta

from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile
from audit.models import AuditEntry
from cases.models import CaseEvent
from leads.models import Lead, LeadEvent
from messaging.models import ClientMessage
from signin.models import AuthEvent

from . import review, scan, signins, watch
from .models import Warning
from .permissions import can_manage

WATCHED_ROLES = ['caller', 'process', 'cpa', 'billing', 'support']
DAY = timedelta(days=1)


def require(user):
    if not can_manage(user):
        raise PermissionDenied('Only Compliance can open this screen.')


def team_stats(now):
    """One row per watched team member, with the numbers behind their risk score."""
    people = list(Profile.objects.filter(role__in=WATCHED_ROLES, status='active').order_by('full_name'))
    S = {p.pk: {'id': p.pk, 'name': p.full_name, 'role': p.role, 'email': p.email, 'flags': 0, 'open': 0, 'untouched': 0, 'cb': 0, 'sla': 0,
                'warn': 0, 'unack': 0, 'sus': 0, 'notes': 0, 'msgs': 0, 'last': None} for p in people}

    def touch(pid, t):
        s = S.get(pid)
        if s and t and (s['last'] is None or t > s['last']):
            s['last'] = t

    for i in review.items(scan.rules()):
        s = S.get(i['by_id'])
        if not s:
            continue
        touch(i['by_id'], i['at'])
        if i['at'] >= now - 7 * DAY:
            s['msgs' if i['kind'] == 'email' else 'notes'] += 1
        if i['state'] in ('open', 'violation'):
            s['flags'] += 1
            s['open'] += i['state'] == 'open'

    active = Lead.objects.filter(case__isnull=True).exclude(status__in=watch.DONE)
    filters = watch.group_filters(now)
    for key, field in (('untouched', 'untouched'), ('cb', 'cb')):
        for owner in active.filter(filters[key]).values_list('owner', flat=True):
            if owner in S:
                S[owner][field] += 1
    for item in watch.waiting_items(now):
        if item['state'] == 'breach' and item['owner'] and item['owner']['id'] in S:
            S[item['owner']['id']]['sla'] += 1
    for w in Warning.objects.filter(person__in=S):
        s = S[w.person_id]
        if w.severity != 'Notice' and w.created_at >= now - 90 * DAY:
            s['warn'] += 1
        s['unack'] += w.acknowledged_at is None
    for r in signins.build(now):
        s = S.get(r['person_id'])
        if not s:
            continue
        if r['ok']:
            touch(r['person_id'], r['at'])
            if r['flags'] and not r['review'] and r['at'] >= now - 7 * DAY:
                s['sus'] += 1
    for s in S.values():
        s['score'] = min(100, s['open'] * 18 + s['flags'] * 6 + s['untouched'] * 4 + s['cb'] * 3 + s['sla'] * 8 + s['warn'] * 10 + s['sus'] * 12)
    return sorted(S.values(), key=lambda s: -s['score'])


def timeline(person, now):
    """What one person did in the last 7 days."""
    since = now - 7 * DAY
    rules = scan.rules()
    ev = []

    def add(t, kind, cls, h, sub='', go=None):
        ev.append({'at': t, 'kind': kind, 'cls': cls, 'h': h, 'sub': sub, 'go': go})

    for r in signins.build(now):
        if r['person_id'] == person.pk or (not r['ok'] and r['email'] == person.email):
            if r['at'] >= since:
                add(r['at'], 'login', ('warn' if r['flags'] else 'ok') if r['ok'] else 'bad', 'Signed in' if r['ok'] else 'Failed sign-in',
                    ' · '.join(x for x in [r['ip'] or '', r['device'], ', '.join(r['flags'])] if x))
    for m in ClientMessage.objects.filter(by=person, direction='out', at__gte=since).select_related('lead'):
        text = (m.subject + ' - ' if m.subject else '') + m.body
        hit = bool(scan.hits(rules, m.channel, text))
        add(m.at, 'msg', 'bad' if hit else '', f'{m.get_channel_display()} · {m.lead.name}', text[:90], 'conversation/' + m.lead.lead_id)
    for e in LeadEvent.objects.filter(by=person, kind='remark', at__gte=since).select_related('lead'):
        add(e.at, 'call', 'bad' if scan.hits(rules, 'call', e.text) else '', 'Call note · ' + e.lead.name, e.text[:90], 'lead/' + e.lead.lead_id)
    for e in CaseEvent.objects.filter(by=person, at__gte=since).select_related('case__lead'):
        add(e.at, 'case', '', f'Case {e.case.case_id} · {e.case.lead.name}', e.text[:120], 'case/' + e.case.case_id)
    for a in AuditEntry.objects.filter(user_id=person.pk, at__gte=since).exclude(action__startswith='login.')[:300]:
        add(a.at, 'audit', 'bad' if a.result in ('alert', 'blocked') else '', a.event, a.record)
    for w in Warning.objects.filter(person=person):
        add(w.created_at, 'warn', 'bad', f'{w.severity} issued · {w.category}', w.reason)
        if w.acknowledged_at:
            add(w.acknowledged_at, 'warn', 'ok', 'Acknowledged ' + w.warning_id, w.reply)
    ev.sort(key=lambda e: e['at'], reverse=True)
    return ev[:300]


class AgentActivityView(APIView):
    def get(self, request):
        require(request.user)
        now = timezone.now()
        agents = team_stats(now)
        if not agents:
            return Response({'agents': [], 'selected': None, 'events': []})
        try:
            pick = int(request.query_params.get('unit', agents[0]['id']))
        except ValueError:
            pick = agents[0]['id']
        selected = next((a for a in agents if a['id'] == pick), None)
        if not selected:
            raise Http404
        person = Profile.objects.get(pk=pick)
        return Response({'agents': agents, 'selected': selected, 'events': timeline(person, now)})


class OverviewView(APIView):
    def get(self, request):
        require(request.user)
        now = timezone.now()
        rows = review.items(scan.rules())
        open_flags = [i for i in rows if i['state'] == 'open']
        waiting = watch.waiting_items(now)
        breached = [w for w in waiting if w['state'] == 'breach']
        sus = [r for r in signins.build(now) if r['ok'] and r['flags'] and not r['review'] and r['at'] >= now - 7 * DAY]
        warnings = Warning.objects.all()
        active = Lead.objects.filter(case__isnull=True).exclude(status__in=watch.DONE)
        filters = watch.group_filters(now)
        attention = (
            [{'icon': 'mail', 'at': i['at'], 'head': f"{i['hits'][0]} · {'Email' if i['kind'] == 'email' else 'Call note'} by {i['by']} about {i['lead']}", 'sub': i['text'][:120], 'go': 'callreview'} for i in open_flags[:5]]
            + [{'icon': 'clock', 'at': w['since'], 'head': f"No reply yet · {w['client']} · {w['channel']}", 'sub': 'With ' + (w['owner']['name'] if w['owner'] else w['team']), 'go': 'cmpsla'} for w in breached[:4]]
            + [{'icon': 'lock', 'at': r['at'], 'head': f"{r['flags'][0]} · {r['person']}", 'sub': f"{r['ip'] or ''} · {r['device']}", 'go': 'cmplogins'} for r in sus[:3]]
        )
        attention.sort(key=lambda a: a['at'], reverse=True)
        return Response({
            'kpis': {
                'to_review': len(open_flags), 'violations': sum(i['state'] == 'violation' for i in rows),
                'untouched': active.filter(filters['untouched']).count(), 'callbacks': active.filter(filters['cb']).count(),
                'overdue': len(breached), 'risk': sum(w['state'] == 'risk' for w in waiting), 'suspicious': len(sus),
                'unacknowledged': warnings.filter(acknowledged_at__isnull=True).count(), 'warnings': warnings.count(),
            },
            'attention': attention,
            'board': team_stats(now)[:7],
        })
