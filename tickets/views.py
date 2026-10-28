from datetime import timedelta

from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile
from audit import core as audit
from cases.models import Case
from securedata.permissions import lead_for

from . import services
from .models import CATEGORIES, CHANNELS, PRIORITIES, Ticket
from .permissions import can_raise, can_work, visible_tickets

HOUR = timedelta(hours=1)
FILTERS = ['open', 'risk', 'mine', 'closed']
SOURCES = ['client', 'agent', 'billing', 'cpa', 'team']


def raised_label(t):
    who = t.raised_by.full_name if t.raised_by else ''
    return {
        'client': f'Client · {t.channel}', 'agent': f'Agent · {who}', 'billing': 'Billing team',
        'cpa': f'CPA · {who}', 'team': f'Raised by {who}' if who else 'Team',
    }[t.source]


def person(p):
    return {'id': p.id, 'name': p.full_name} if p else None


def summary(t, now):
    return {
        'id': t.ticket_id, 'subject': t.subject, 'lead_id': t.lead.lead_id, 'client': t.lead.name, 'channel': t.channel,
        'category': t.category, 'priority': t.priority, 'status': t.status, 'owner': person(t.owner), 'source': t.source,
        'raised_by': raised_label(t), 'created_at': t.created_at, 'first_response_at': t.first_response_at,
        'sla_due': t.sla_due, 'csat': t.csat, 'csat_sent': t.csat_sent,
        'is_new': t.status == 'open' and not t.first_response_at and now - t.created_at < 3 * HOUR,
    }


def detail(t, user, now):
    try:
        case = t.lead.case
        case_json = {'case_id': case.case_id, 'return_type': case.return_type, 'status': case.status}
    except Case.DoesNotExist:
        case_json = None
    repeats = Ticket.objects.filter(lead=t.lead, created_at__gte=now - timedelta(days=14)).count()
    return {
        **summary(t, now), 'case': case_json, 'repeats': repeats, 'can_work': can_work(user),
        'messages': [{'kind': m.kind, 'by': m.by.full_name if m.by else None, 'text': m.text, 'at': m.at}
                     for m in t.messages.select_related('by')],
    }


def get_ticket(request, ticket_id):
    qs = visible_tickets(request.user, Ticket.objects.select_related('lead', 'owner', 'raised_by'))
    ticket = qs.filter(ticket_id=ticket_id.upper()).first()
    if not ticket:
        raise Http404  # we don't say whether it exists
    return ticket


class CreateSerializer(serializers.Serializer):
    lead_id = serializers.CharField(max_length=20)
    subject = serializers.CharField(max_length=200)
    body = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    channel = serializers.CharField(max_length=20)
    category = serializers.CharField(required=False, allow_blank=True, max_length=30)
    priority = serializers.CharField(required=False, allow_blank=True, max_length=10)


class UpdateSerializer(serializers.Serializer):
    category = serializers.CharField(required=False, max_length=30)
    priority = serializers.CharField(required=False, max_length=10)
    owner_id = serializers.IntegerField(required=False, allow_null=True)


class TextSerializer(serializers.Serializer):
    text = serializers.CharField(allow_blank=True, max_length=4000)


class TeamSerializer(serializers.Serializer):
    team = serializers.CharField(max_length=20)


class TicketListView(APIView):
    def get(self, request):
        now = timezone.now()
        qs = visible_tickets(request.user, Ticket.objects.select_related('lead', 'owner', 'raised_by'))
        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.filter(Q(ticket_id__icontains=q) | Q(subject__icontains=q) | Q(lead__name__icontains=q) | Q(lead__lead_id__icontains=q))
        everything = list(qs)
        me = request.user

        tests = {
            'open': lambda t: t.status == 'open',
            'risk': lambda t: t.status == 'open' and t.sla_due - now < HOUR,
            'mine': lambda t: t.status == 'open' and t.owner_id == me.id,
            'closed': lambda t: t.status == 'closed',
        }
        flt = request.query_params.get('filter', 'open')
        source = request.query_params.get('source', 'all')
        if flt not in tests:
            raise ValidationError('Unknown filter.')
        in_source = lambda t: source == 'all' or t.source == source
        rows = [t for t in everything if tests[flt](t) and in_source(t)]
        if request.query_params.get('sort') == 'new':
            rows.sort(key=lambda t: t.created_at, reverse=True)
        else:
            rows.sort(key=lambda t: t.sla_due)

        opened = [t for t in everything if t.status == 'open']
        answered = [t for t in everything if t.first_response_at]
        rated = [t.csat for t in everything if t.csat]
        return Response({
            'tickets': [summary(t, now) for t in rows],
            'counts': {k: sum(1 for t in everything if tests[k](t) and in_source(t)) for k in FILTERS},
            'source_counts': {k: sum(1 for t in everything if tests[flt](t) and (k == 'all' or t.source == k)) for k in ['all'] + SOURCES},
            'kpis': {
                'open': len(opened), 'by_teams': sum(1 for t in opened if t.source != 'client'),
                'at_risk': sum(1 for t in opened if tests['risk'](t)),
                'first_response_minutes': round(sum((t.first_response_at - t.created_at).total_seconds() for t in answered) / len(answered) / 60) if answered else None,
                'csat': round(sum(rated) / len(rated), 1) if rated else None,
            },
            'can_work': can_work(me), 'can_raise': can_raise(me),
        })

    def post(self, request):
        s = CreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        lead = lead_for(request.user, d['lead_id'])
        if not lead:
            raise ValidationError('We couldn’t find that client. Check the lead ID.')
        ticket = services.create(request, request.user, lead, d['subject'], d.get('body'), d['channel'], d.get('category'), d.get('priority'))
        return Response(detail(ticket, request.user, timezone.now()), status=http.HTTP_201_CREATED)


class TicketMetaView(APIView):
    def get(self, request):
        owners = Profile.objects.filter(role__in=services.OWNER_ROLES).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')
        return Response({
            'channels': CHANNELS, 'categories': CATEGORIES, 'priorities': PRIORITIES, 'teams': list(services.TASK_TEAMS),
            'owners': [person(p) for p in owners], 'can_raise': can_raise(request.user), 'can_work': can_work(request.user),
        })


class TicketDetailView(APIView):
    def get(self, request, ticket_id):
        ticket = get_ticket(request, ticket_id)
        audit.record(request, 'ticket.view', 'Viewed a ticket', services.about(ticket))
        return Response(detail(ticket, request.user, timezone.now()))

    def patch(self, request, ticket_id):
        ticket = get_ticket(request, ticket_id)
        s = UpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        services.update(request, ticket, request.user, d.get('category'), d.get('priority'), d.get('owner_id'), 'owner_id' in d)
        return Response(detail(ticket, request.user, timezone.now()))


class _Action(APIView):
    """A ticket action that takes no input or one field, and returns the refreshed ticket."""

    def run(self, request, ticket, data):
        raise NotImplementedError

    def post(self, request, ticket_id):
        ticket = get_ticket(request, ticket_id)
        self.run(request, ticket, request.data)
        ticket.refresh_from_db()
        return Response(detail(ticket, request.user, timezone.now()))


class TicketReplyView(_Action):
    def run(self, request, ticket, data):
        s = TextSerializer(data=data)
        s.is_valid(raise_exception=True)
        services.reply(request, ticket, request.user, s.validated_data['text'])


class TicketCloseView(_Action):
    def run(self, request, ticket, data):
        services.close(request, ticket, request.user)


class TicketReopenView(_Action):
    def run(self, request, ticket, data):
        services.reopen(request, ticket, request.user)


class TicketConvertView(_Action):
    def run(self, request, ticket, data):
        s = TeamSerializer(data=data)
        s.is_valid(raise_exception=True)
        services.convert_to_task(request, ticket, request.user, s.validated_data['team'])
