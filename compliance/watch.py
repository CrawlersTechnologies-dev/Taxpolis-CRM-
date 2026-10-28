"""Lead watch and Response SLA: who is letting leads and client messages go cold. Computed from the live tables, nothing stored."""
from datetime import timedelta

from django.db.models import Count, Max, Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from leads.models import Lead
from messaging.models import ClientMessage, StrayMessage
from tickets.models import SLA_HOURS, Ticket

from .permissions import can_manage

H = timedelta(hours=1)
DONE = ('dnc', 'wrong', 'not_interested', 'client')
LIMIT = 100

# key, title, description
GROUPS = [
    ('untouched', 'Untouched over 24h', 'Assigned but never worked'),
    ('cb', 'Missed call backs', 'Call back time passed over 1h ago'),
    ('int', 'Interested · no link', 'Interested for 24h+ with no follow-up'),
    ('cold', 'No answer · 3+ days', 'Not retried for 3 days'),
    ('unas', 'Unassigned over 4h', 'New leads nobody owns'),
]


def require(user):
    if not can_manage(user):
        raise PermissionDenied('Only Compliance can open this screen.')


def group_filters(now):
    return {
        'untouched': Q(owner__isnull=False, status='new', last_touch_at__lt=now - 24 * H),
        'cb': Q(status='callback', callback_at__lt=now - H),
        'int': Q(status='interested', last_touch_at__lt=now - 24 * H),
        'cold': Q(status='no_answer', last_touch_at__lt=now - 3 * 24 * H),
        'unas': Q(owner__isnull=True, status='new', created_at__lt=now - 4 * H),
    }


class LeadWatchView(APIView):
    def get(self, request):
        require(request.user)
        now = timezone.now()
        active = Lead.objects.filter(case__isnull=True).exclude(status__in=DONE)
        filters = group_filters(now)
        counts = {k: active.filter(f).count() for k, f in filters.items()}
        key = request.query_params.get('group', 'untouched')
        if key not in filters:
            key = 'untouched'
        qs = active.filter(filters[key]).select_related('owner')
        by_owner = [{'id': r['owner'], 'name': r['owner__full_name'], 'n': r['n']} for r in
                    qs.values('owner', 'owner__full_name').annotate(n=Count('id')).order_by('-n')]
        rows = [{
            'lead_id': l.lead_id, 'name': l.name, 'visa': l.visa, 'state': l.state, 'status': l.status,
            'owner': {'id': l.owner_id, 'name': l.owner.full_name} if l.owner else None,
            'last_touch_at': l.callback_at if key == 'cb' and l.callback_at else l.last_touch_at, 'created_at': l.created_at,
        } for l in qs.order_by('last_touch_at')[:LIMIT]]
        return Response({
            'groups': [{'key': k, 'title': t, 'hint': d, 'count': counts[k]} for k, t, d in GROUPS],
            'group': key, 'rows': rows, 'total': sum(by_owner[i]['n'] for i in range(len(by_owner))), 'by_owner': by_owner,
            'active': active.count(),
        })


def waiting_items(now):
    """Client messages nobody has answered yet."""
    items = []
    incoming = (ClientMessage.objects.filter(direction='in').values('lead').annotate(last=Max('at')))
    for r in incoming:
        lead = Lead.objects.select_related('owner').filter(pk=r['lead']).first()
        if not lead:
            continue
        last_in = ClientMessage.objects.filter(lead=lead, direction='in', at=r['last']).order_by('-id').first()
        answered = (ClientMessage.objects.filter(lead=lead, direction='out', at__gt=last_in.at).exists()
                    or lead.events.filter(kind='remark', at__gt=last_in.at).exists())
        if answered:
            continue
        sla = 4 * H if last_in.channel == 'email' else H
        items.append({'key': f'm{last_in.pk}', 'channel': {'email': 'Email', 'whatsapp': 'WhatsApp', 'sms': 'SMS'}.get(last_in.channel, last_in.channel),
                      'client': lead.name, 'lead_id': lead.lead_id, 'owner': {'id': lead.owner_id, 'name': lead.owner.full_name} if lead.owner else None,
                      'team': 'Calling agents', 'since': last_in.at, 'text': (last_in.body or '')[:140], 'sla': sla, 'go': 'conversation/' + lead.lead_id})
    for t in Ticket.objects.filter(status='open', first_response_at__isnull=True, source='client').select_related('lead', 'owner'):
        items.append({'key': f't{t.pk}', 'channel': 'Ticket', 'client': t.lead.name, 'lead_id': t.lead.lead_id,
                      'owner': {'id': t.owner_id, 'name': t.owner.full_name} if t.owner else None, 'team': 'Support', 'since': t.created_at,
                      'text': t.subject, 'sla': timedelta(hours=SLA_HOURS.get(t.priority, 24)), 'go': 'ticket/' + t.ticket_id})
    latest = {}
    for s in StrayMessage.objects.order_by('at', 'id'):
        latest[s.phone_key] = s
    for s in latest.values():
        items.append({'key': f'u{s.pk}', 'channel': 'WhatsApp inbox', 'client': s.profile_name or f'Unknown ···{s.phone_key[-4:]}', 'lead_id': None,
                      'owner': None, 'team': 'Support', 'since': s.at, 'text': (s.body or '')[:140], 'sla': H, 'go': 'inbox'})
    for i in items:
        wait = now - i['since']
        i['wait_seconds'] = int(wait.total_seconds())
        i['sla_seconds'] = int(i.pop('sla').total_seconds())
        i['state'] = 'breach' if i['wait_seconds'] > i['sla_seconds'] else 'risk' if i['wait_seconds'] > i['sla_seconds'] * 0.6 else 'ok'
    items.sort(key=lambda i: i['wait_seconds'] / i['sla_seconds'], reverse=True)
    return items


class ResponseSlaView(APIView):
    def get(self, request):
        require(request.user)
        items = waiting_items(timezone.now())
        return Response({
            'items': items[:200],
            'kpis': {'breach': sum(i['state'] == 'breach' for i in items), 'risk': sum(i['state'] == 'risk' for i in items),
                     'total': len(items), 'oldest_seconds': max((i['wait_seconds'] for i in items), default=None)},
        })
