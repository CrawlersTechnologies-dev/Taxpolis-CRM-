from django.conf import settings
from django.db.models import Count, Max, Q

from accounts import phones
from django.http import Http404
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from leads.models import Lead
from leads.permissions import can, visible_leads

from . import conversations, numbers, services
from .models import CHANNELS, ClientMessage, MessageTemplate
from telephony import consent, provider

from .views import template_json


def message_json(m):
    return {'id': m.pk, 'channel': m.channel, 'direction': m.direction, 'subject': m.subject, 'body': m.body,
            'by': m.by.full_name if m.by else None, 'template': m.template_name, 'delivery': m.delivery, 'error': m.error,
            'seen': m.seen, 'at': m.at, 'sent_to': m.sent_to}


def get_lead(request, lead_id):
    """The lead, if this person may open its conversation; otherwise not found (we don't say whether it exists)."""
    if not has(request.user, 'mod.comms'):
        raise PermissionDenied('Your role can’t open Conversations.')
    lead = Lead.objects.select_related('owner').filter(lead_id=lead_id.upper()).first()
    if not lead or not conversations.can_read(request.user, lead):
        raise Http404
    return lead


class SendSerializer(serializers.Serializer):
    channel = serializers.CharField(max_length=10)
    subject = serializers.CharField(required=False, allow_blank=True, max_length=200)
    body = serializers.CharField(allow_blank=True, max_length=4000)
    template_id = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    to = serializers.ChoiceField(choices=['main', 'alt', 'both'], required=False, default='main')


class ConversationListView(APIView):
    """Clients this person may see who have messages, newest first."""

    def get(self, request):
        if not has(request.user, 'mod.comms'):
            raise PermissionDenied('Your role can’t open Conversations.')
        hidden = numbers.hidden_numbers(request.user)  # WhatsApp chats on other teams' numbers stay out of sight
        shown = ClientMessage.objects.exclude(channel='whatsapp', number__in=hidden)
        leads = visible_leads(request.user, Lead.objects.filter(pk__in=shown.values('lead')))
        q = request.query_params.get('q', '').strip()
        if q:
            leads = leads.filter(Q(name__icontains=q) | Q(lead_id__icontains=q))
        channel = request.query_params.get('channel', '')
        if channel in CHANNELS:
            leads = leads.filter(messages__channel=channel)
        ok = ~Q(messages__channel='whatsapp', messages__number__in=hidden)
        leads = leads.annotate(last_at=Max('messages__at', filter=ok), unseen=Count('messages', filter=Q(messages__direction='in', messages__seen=False) & ok, distinct=True)) \
            .order_by('-last_at')[:200]
        rows = list(leads)
        last = {}
        for m in ClientMessage.objects.filter(lead__in=rows).exclude(channel='whatsapp', number__in=hidden).order_by('-at', '-id'):
            last.setdefault(m.lead_id, m)
        return Response({'conversations': [{
            'lead_id': l.lead_id, 'name': l.name, 'unseen': l.unseen,
            'last': {'channel': last[l.pk].channel, 'direction': last[l.pk].direction, 'preview': (last[l.pk].subject or last[l.pk].body)[:80], 'at': last[l.pk].at},
        } for l in rows], 'can_send': any(conversations.allowed_channels(request.user))})


class ConversationView(APIView):
    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        user = request.user
        status = services.channel_status()
        try:
            case = {'case_id': lead.case.case_id, 'status': lead.case.status}
        except Exception:
            case = None
        from django.core.cache import cache
        from . import invytra_pull
        if cache.add(f'wa-delivery:{lead.pk}', 1, 30):  # what really happened to this client's recent WhatsApp messages (at most every 30 s)
            invytra_pull.refresh_delivery(lead.messages.filter(channel='whatsapp', direction='out', delivery='sent').order_by('-at')[:5])
        sendable = can(user, 'message', lead)
        channels = {c: {'reason': conversations.channel_block(user, lead, c, status)} for c in CHANNELS}
        templates = [template_json(t, status) for t in services.visible_templates(user, MessageTemplate.objects.all())
                     if t.status == 'active' and (t.channel != 'whatsapp' or t.approval == 'approved')]
        audit.record(request, 'conversation.view', 'Viewed a client conversation', f'{lead.lead_id} · {lead.name}')
        return Response({
            'lead': {'lead_id': lead.lead_id, 'name': lead.name, 'status': lead.status, 'agent': lead.owner.full_name if lead.owner else None,
                     'phone': phones.shown(lead.phone), 'email': lead.email, 'alt_phone': phones.shown(lead.alt_phone), 'alt_email': lead.alt_email,
                     'consent': {'call': lead.consent_call, 'whatsapp': lead.consent_whatsapp, 'sms': lead.consent_sms},
                     'sms_proof': consent.summary(lead)},
            'case': case, 'messages': [message_json(m) for m in lead.messages.select_related('by').exclude(channel='whatsapp', number__in=numbers.hidden_numbers(user))],
            'can_send': sendable and any(not v['reason'] for v in channels.values()),
            'read_only_reason': '' if sendable else ('This client asked not to be contacted.' if lead.status == 'dnc' else 'Read-only view.'),
            'channels': channels, 'templates': templates if sendable else [],
            'variables': conversations.variables_for(user, lead),
            'simulator': bool(settings.DEBUG and user.role == Role.OWNER and provider.mode() == 'fake'),  # the test tool for pretend replies
        })


class ConversationSendView(APIView):
    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        s = SendSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        m = conversations.send(request, request.user, lead, d['channel'], d.get('subject'), d['body'], d.get('template_id'), d['to'])
        return Response(message_json(m), status=http.HTTP_201_CREATED)


class ConversationReadView(APIView):
    """Mark the client's received messages as seen."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        if request.user.role != 'compliance':  # reading as Compliance doesn't clear the team's unread count
            lead.messages.filter(direction='in', seen=False).update(seen=True)
        return Response(status=http.HTTP_204_NO_CONTENT)
