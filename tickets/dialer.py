"""Support's ticket leads and ticket dialer: the clients with open tickets, to phone one after another.
Not-contacted and urgent tickets come first. Calls are made from Support's own phone (tap-to-call) and the outcome is logged here."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import phones
from audit import core as audit
from securedata.scan import sensitive_kind

from . import services
from filing.models import IrsDues

from .models import CALL_OUTCOMES, RESOLVE_CHANNELS, Ticket, TicketCall, TicketMessage
from .permissions import can_work
from .views import raised_label, resolution_json

# Where the client is (for "their time"): the US state's usual zone, Central by default.
EAST = {'New York', 'Florida', 'Georgia', 'Massachusetts', 'Virginia', 'New Jersey', 'Pennsylvania', 'North Carolina', 'Ohio', 'Michigan', 'Maryland', 'Connecticut'}
PACIFIC = {'California', 'Washington', 'Oregon', 'Nevada'}
CALLING_HOURS = (8, 21)


def local_time(state):
    zone = 'America/New_York' if state in EAST else 'America/Los_Angeles' if state in PACIFIC else 'America/Chicago'
    now = timezone.now().astimezone(ZoneInfo(zone))
    return {'time': now.strftime('%I:%M %p').lstrip('0'), 'zone': now.strftime('%Z'), 'ok': CALLING_HOURS[0] <= now.hour < CALLING_HOURS[1]}


def need_support(user):
    if not can_work(user):
        raise PermissionDenied('Only the Support team can use the ticket dialer.')


def row(t, now):
    lead = t.lead
    calls = list(t.calls.all())
    first = next((m for m in t.messages.all() if m.kind == 'client'), None)
    replied = any(m.kind == TicketMessage.Kind.AGENT for m in t.messages.all())
    return {'id': t.ticket_id, 'client': lead.name, 'lead_id': lead.lead_id, 'phone': phones.shown(lead.phone), 'alt_phone': phones.shown(lead.alt_phone), 'email': lead.email,
            'state': lead.state, 'local': local_time(lead.state), 'category': t.category, 'priority': t.priority, 'subject': t.subject, 'text': (first.text if first else t.subject)[:300],
            'owner': t.owner.full_name if t.owner else '', 'created_at': t.created_at, 'called': len(calls), 'contacted': t.contacted_at is not None,
            'last_call': {'outcome': calls[0].outcome, 'at': calls[0].at, 'by': calls[0].by.full_name if calls[0].by else '', 'notes': calls[0].notes} if calls else None,
            'consent': lead.consent_call and lead.status != 'dnc', 'status': t.status, 'owner_id': t.owner_id, 'raised_by': raised_label(t), 'source': t.source,
            'replied': replied, 'fresh': t.status == Ticket.Status.OPEN and not t.contacted_at and not calls and not replied, 'resolution': resolution_json(t)}


def rows_for(qs):
    qs = qs.select_related('lead', 'owner', 'raised_by', 'resolved_by').prefetch_related('calls__by', 'messages')
    now = timezone.now()
    return [row(t, now) for t in qs]


def queue():
    qs = (Ticket.objects.filter(status=Ticket.Status.OPEN).select_related('lead', 'owner', 'raised_by', 'resolved_by').prefetch_related('calls__by', 'messages'))
    now = timezone.now()
    rows = [row(t, now) for t in qs]
    rows.sort(key=lambda r: (r['contacted'], r['priority'] != 'Urgent', r['created_at']))
    return rows


class DialerView(APIView):
    def get(self, request):
        need_support(request.user)
        rows = queue()
        today = timezone.now() - timedelta(days=1)
        return Response({'queue': rows, 'outcomes': CALL_OUTCOMES, 'channels': RESOLVE_CHANNELS, 'me': request.user.pk,
                         'kpis': {'open': len(rows), 'not_contacted': sum(1 for r in rows if r['fresh']),
                                  'called_today': TicketCall.objects.filter(at__gte=today).values('ticket').distinct().count(),
                                  'closed_today': Ticket.objects.filter(closed_at__gte=today).count()}})


CLOSED_SHOWN = 300  # the most recent closed tickets listed on Ticket leads; older ones stay on Tickets


class LeadsView(APIView):
    """Support's Ticket leads: every client with a ticket, open ones first, and the clients with IRS dues to help with."""

    def get(self, request):
        need_support(request.user)
        open_rows = queue()
        closed_qs = Ticket.objects.filter(status=Ticket.Status.CLOSED)
        closed_rows = rows_for(closed_qs.order_by('-closed_at')[:CLOSED_SHOWN])
        return Response({'rows': open_rows + closed_rows, 'outcomes': CALL_OUTCOMES, 'channels': RESOLVE_CHANNELS, 'me': request.user.pk,
                         'kpis': {'total': len(open_rows) + closed_qs.count(), 'open': len(open_rows), 'not_contacted': sum(1 for r in open_rows if r['fresh']),
                                  'closed': closed_qs.count(), 'dues': IrsDues.objects.exclude(status='cleared').count()}})


class CallView(APIView):
    """Log the outcome of a call. If the issue is sorted the ticket can be closed in the same step."""

    @transaction.atomic
    def post(self, request, ticket_id):
        need_support(request.user)
        t = Ticket.objects.select_related('lead').filter(ticket_id=ticket_id.upper()).first()
        if not t:
            raise ValidationError('Ticket not found.')
        d = request.data
        outcome = d.get('outcome')
        if outcome not in CALL_OUTCOMES:
            raise ValidationError('Pick how the call went.')
        notes = str(d.get('notes') or '').strip()[:500]
        if sensitive_kind(notes):
            raise ValidationError('The notes seem to contain an SSN or account number. Remove it.')
        try:
            secs = max(0, min(int(float(d.get('duration') or 0)), 6 * 3600))
        except (TypeError, ValueError):
            secs = 0
        TicketCall.objects.create(ticket=t, by=request.user, outcome=outcome, notes=notes, duration=secs)
        if not t.contacted_at and outcome.startswith('Connected'):
            t.contacted_at = timezone.now()
            t.save(update_fields=['contacted_at'])
        TicketMessage.objects.create(ticket=t, kind=TicketMessage.Kind.SYSTEM, by=request.user, text=f'Call by {request.user.full_name} · {outcome}' + (f' · {notes}' if notes else ''))
        if d.get('resolve') is True and t.status == Ticket.Status.OPEN:
            services.close(request, t, request.user)
        audit.record(request, 'ticket.call', f'Called the client about a ticket ({outcome})', f'{t.ticket_id} · {t.lead.name}')
        return Response({'ok': True, 'ticket': t.ticket_id})
