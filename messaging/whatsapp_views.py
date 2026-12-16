import json

from django.conf import settings

from accounts import phones
from django.db.models import Count, Max, Q
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.utils import timezone
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases.models import Case
from leads.models import Lead, phone_key
from leads.permissions import visible_leads
from tickets.models import Ticket

from accounts.roleperms import has

from . import invytra, invytra_events, invytra_pull, whatsapp
from . import numbers
from .models import ClientMessage, StrayMessage

MAX_WEBHOOK_BYTES = 1_000_000


@method_decorator(csrf_exempt, name='dispatch')
class WebhookView(View):
    """Meta calls this. No sign-in: every request is checked with the shared secret instead."""

    def get(self, request):
        """Meta's one-time check that this address is ours."""
        if not whatsapp.configured():
            raise Http404
        if request.GET.get('hub.mode') == 'subscribe' and whatsapp.valid_verify_token(request.GET.get('hub.verify_token')):
            return HttpResponse(request.GET.get('hub.challenge', ''), content_type='text/plain')
        return HttpResponseForbidden()

    def post(self, request):
        if not whatsapp.configured():
            raise Http404
        raw = request.body
        if len(raw) > MAX_WEBHOOK_BYTES:
            return HttpResponse(status=413)
        if not whatsapp.valid_signature(raw, request.headers.get('X-Hub-Signature-256')):
            return HttpResponseForbidden()
        try:
            payload = whatsapp.parse(raw)
        except ValidationError:
            return HttpResponse(status=400)
        whatsapp.ingest(payload)
        return HttpResponse(status=200)  # always 200 once it is ours, so Meta doesn't keep retrying


@method_decorator(csrf_exempt, name='dispatch')
class InvytraWebhookView(View):
    """Invytra calls this with every incoming message, outgoing message and delivery update.
    No sign-in: every call is checked with the webhook secret (Invytra-Signature) instead."""

    def post(self, request):
        if not settings.INVYTRA_WEBHOOK_SECRET:
            raise Http404
        raw = request.body
        if len(raw) > MAX_WEBHOOK_BYTES:
            return HttpResponse(status=413)
        if not invytra.verify_signature(raw, request.headers.get('Invytra-Signature')):
            return HttpResponseForbidden()
        try:
            event = json.loads(raw)
        except ValueError:
            return HttpResponse(status=400)
        if not isinstance(event, dict):
            return HttpResponse(status=400)
        invytra_events.handle(request, event)
        return HttpResponse(status=200)  # always 200 once it is ours, so Invytra doesn't keep retrying


class PullView(APIView):
    """Ask Invytra for incoming messages we haven't got yet (the inbox and conversations screens do this on their own)."""

    def post(self, request):
        if not (has(request.user, 'mod.support') or has(request.user, 'mod.comms')):
            raise PermissionDenied('Your role can’t open WhatsApp messages.')
        try:
            return Response(invytra_pull.pull(request))
        except invytra.InvytraError as error:
            raise ValidationError(error.message)


# ---- the staff inbox ----

def _preview(text):
    return (text or '')[:80]


class LinkSerializer(serializers.Serializer):
    lead_id = serializers.CharField(max_length=20)


class SimulateSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=30)
    body = serializers.CharField(max_length=1000)
    name = serializers.CharField(required=False, allow_blank=True, max_length=150)


THREAD_LIMIT = 100


class InboxView(APIView):
    """Every WhatsApp thread this person may see: clients, plus numbers that match no lead."""

    def get(self, request):
        whatsapp.require_inbox(request.user)
        q = request.query_params.get('q', '').strip()
        hidden = numbers.hidden_numbers(request.user)  # numbers that belong to other teams
        mine = ClientMessage.objects.filter(channel='whatsapp').exclude(number__in=hidden)
        leads = visible_leads(request.user, Lead.objects.filter(pk__in=mine.values('lead'))).distinct()
        if q:
            leads = leads.filter(Q(name__icontains=q) | Q(lead_id__icontains=q) | Q(phone_key__icontains=q))
        unseen_q = Q(messages__channel='whatsapp', messages__direction='in', messages__seen=False) & ~Q(messages__number__in=hidden)
        leads = list(leads.annotate(unseen=Count('messages', filter=unseen_q, distinct=True)))
        last = {}
        for m in ClientMessage.objects.filter(lead__in=leads, channel='whatsapp').exclude(number__in=hidden).order_by('-at', '-id'):
            last.setdefault(m.lead_id, m)
        cases = {c.lead_id: c for c in Case.objects.filter(lead__in=leads)}
        open_tickets = dict(Ticket.objects.filter(lead__in=leads, status='open').values_list('lead').annotate(n=Count('id')))
        threads = [{
            'key': f'L:{lead.lead_id}', 'lead_id': lead.lead_id, 'name': lead.name, 'phone': phones.shown(lead.phone),
            'opted_in': lead.consent_whatsapp, 'unseen': lead.unseen, 'needs_reply': last[lead.pk].direction == 'in',
            'last': {'direction': last[lead.pk].direction, 'text': _preview(last[lead.pk].body), 'at': last[lead.pk].at},
            'case': {'case_id': cases[lead.pk].case_id, 'status': cases[lead.pk].status, 'return_type': cases[lead.pk].return_type} if lead.pk in cases else None,
            'open_tickets': open_tickets.get(lead.pk, 0),
        } for lead in leads]

        strays = StrayMessage.objects.exclude(number__in=hidden)
        if q:
            strays = strays.filter(Q(phone_key__icontains=q) | Q(profile_name__icontains=q))
        grouped = {}
        for s in strays.order_by('at', 'id'):
            g = grouped.setdefault(s.phone_key, {'items': [], 'unseen': 0})
            g['items'].append(s)
            g['unseen'] += 0 if s.seen else 1
        for key, g in grouped.items():
            latest = g['items'][-1]
            name = next((s.profile_name for s in reversed(g['items']) if s.profile_name), '')
            threads.append({
                'key': f'U:{key}', 'lead_id': None, 'name': name or f'Unknown ···{key[-4:]}', 'phone': '+' + latest.phone,
                'opted_in': None, 'unseen': g['unseen'], 'needs_reply': True,
                'last': {'direction': 'in', 'text': _preview(latest.body), 'at': latest.at}, 'case': None, 'open_tickets': 0,
            })
        threads.sort(key=lambda t: t['last']['at'], reverse=True)
        flt = request.query_params.get('filter', 'all')
        shown = [t for t in threads if flt == 'all' or (flt == 'needs_reply' and t['needs_reply']) or (flt == 'unknown' and t['lead_id'] is None)]
        return Response({
            'threads': shown[:THREAD_LIMIT], 'shown_of': len(shown),  # the newest conversations; search finds older ones
            'counts': {'all': len(threads), 'needs_reply': sum(t['needs_reply'] for t in threads), 'unknown': sum(t['lead_id'] is None for t in threads)},
            'connected': invytra.configured(), 'webhook_ready': whatsapp.configured() or bool(settings.INVYTRA_WEBHOOK_SECRET),
            'can_simulate': settings.DEBUG and request.user.role == Role.OWNER,
        })


class StrayView(APIView):
    def _messages(self, request, key):
        whatsapp.require_inbox(request.user)
        messages = list(StrayMessage.objects.filter(phone_key=key).exclude(number__in=numbers.hidden_numbers(request.user)))
        if not messages:
            raise Http404
        return messages

    def get(self, request, key):
        messages = self._messages(request, key)
        return Response({
            'key': f'U:{key}', 'phone': '+' + messages[-1].phone, 'name': next((m.profile_name for m in reversed(messages) if m.profile_name), ''),
            'messages': [{'id': m.pk, 'body': m.body, 'at': m.at} for m in messages],
        })

    def post(self, request, key):
        """Mark this number's messages as seen."""
        self._messages(request, key)
        StrayMessage.objects.filter(phone_key=key, seen=False).update(seen=True)
        return Response(status=http.HTTP_204_NO_CONTENT)


class StrayLinkView(APIView):
    def post(self, request, key):
        whatsapp.require_inbox(request.user)
        s = LinkSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        lead = Lead.objects.filter(lead_id=s.validated_data['lead_id'].upper()).first()
        if not lead:
            raise ValidationError('We couldn’t find that lead. Check the lead ID.')
        moved = whatsapp.link_stray(request, request.user, key, lead)
        return Response({'moved': moved, 'lead_id': lead.lead_id})


class SimulateView(APIView):
    """Development only: pretend a client just sent a message, so the inbox can be tried before WhatsApp is connected."""

    def post(self, request):
        if not settings.DEBUG or request.user.role != Role.OWNER:
            raise Http404
        s = SimulateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        where = whatsapp.receive(d['phone'], d['body'].strip(), d.get('name', ''))
        audit.record(request, 'whatsapp.simulate', 'Simulated an incoming WhatsApp message (test tool)', f'ends {phone_key(d["phone"])[-4:]} · {where}', result='alert')
        return Response({'result': where}, status=http.HTTP_201_CREATED)
