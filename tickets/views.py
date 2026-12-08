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
from .models import CATEGORIES, CHANNELS, PRIORITIES, RESOLVE_CHANNELS, Ticket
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
        'resolution': resolution_json(t),
    }


def resolution_json(t):
    if t.status != Ticket.Status.CLOSED or not t.resolution:
        return None
    return {'note': t.resolution, 'channel': t.resolution_channel, 'by': t.resolved_by.full_name if t.resolved_by else '', 'at': t.closed_at}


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
    qs = visible_tickets(request.user, Ticket.objects.select_related('lead', 'owner', 'raised_by', 'resolved_by'))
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


def due_expr():
    """When each ticket's first answer is due (created + the SLA hours for its priority), worked out in the database."""
    from django.db.models import Case as SqlCase, DateTimeField, DurationField, ExpressionWrapper, F, Value, When
    from .models import SLA_HOURS
    hours = SqlCase(*[When(priority=p, then=Value(timedelta(hours=h))) for p, h in SLA_HOURS.items()], default=Value(timedelta(hours=24)), output_field=DurationField())
    return ExpressionWrapper(F('created_at') + hours, output_field=DateTimeField())


PAGE = 50


class TicketListView(APIView):
    """The ticket list, filtered, counted and paged in the database, so it stays fast with thousands of tickets."""

    def get(self, request):
        from django.db.models import Avg, DurationField, ExpressionWrapper, F
        now = timezone.now()
        me = request.user
        base = visible_tickets(me, Ticket.objects.select_related('lead', 'owner', 'raised_by', 'resolved_by')).annotate(due=due_expr())
        q = request.query_params.get('q', '').strip()
        if q:
            base = base.filter(Q(ticket_id__icontains=q) | Q(subject__icontains=q) | Q(lead__name__icontains=q) | Q(lead__lead_id__icontains=q))
        tests = {
            'open': Q(status='open'),
            'risk': Q(status='open', due__lt=now + HOUR),
            'mine': Q(status='open', owner=me),
            'closed': Q(status='closed'),
        }
        flt = request.query_params.get('filter', 'open')
        source = request.query_params.get('source', 'all')
        if flt not in tests:
            raise ValidationError('Unknown filter.')
        in_source = Q() if source == 'all' else Q(source=source)
        rows = base.filter(tests[flt] & in_source)
        rows = rows.order_by('-created_at', 'id') if request.query_params.get('sort') == 'new' else rows.order_by('due', 'id')
        total = rows.count()
        size = min(200, max(1, int(request.query_params['page_size']))) if request.query_params.get('page_size', '').isdigit() else PAGE
        pages = max(1, -(-total // size))
        page = min(max(1, int(request.query_params['page'])), pages) if request.query_params.get('page', '').isdigit() else 1

        opened = base.filter(tests['open'])
        answered = base.filter(first_response_at__isnull=False)
        avg_response = answered.aggregate(a=Avg(ExpressionWrapper(F('first_response_at') - F('created_at'), output_field=DurationField())))['a']
        rated = base.filter(csat__isnull=False).aggregate(a=Avg('csat'))['a']
        return Response({
            'tickets': [summary(t, now) for t in rows[(page - 1) * size:page * size]],
            'total': total, 'page': page, 'pages': pages, 'page_size': size,
            'counts': {k: base.filter(tests[k] & in_source).count() for k in FILTERS},
            'source_counts': {k: base.filter(tests[flt] & (Q() if k == 'all' else Q(source=k))).count() for k in ['all'] + SOURCES},
            'kpis': {
                'open': opened.count(), 'by_teams': opened.exclude(source='client').count(),
                'at_risk': base.filter(tests['risk']).count(),
                'first_response_minutes': round(avg_response.total_seconds() / 60) if avg_response is not None else None,
                'csat': round(rated, 1) if rated is not None else None,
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
            'channels': CHANNELS, 'resolve_channels': RESOLVE_CHANNELS, 'categories': CATEGORIES, 'priorities': PRIORITIES, 'teams': list(services.TASK_TEAMS),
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


class TicketResolveView(_Action):
    def run(self, request, ticket, data):
        services.resolve(request, ticket, request.user, str(data.get('channel') or ''), str(data.get('note') or ''))


class TicketReopenView(_Action):
    def run(self, request, ticket, data):
        services.reopen(request, ticket, request.user)


class TicketConvertView(_Action):
    def run(self, request, ticket, data):
        s = TeamSerializer(data=data)
        s.is_valid(raise_exception=True)
        services.convert_to_task(request, ticket, request.user, s.validated_data['team'])
