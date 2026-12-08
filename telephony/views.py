from django.conf import settings
from django.http import Http404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from accounts import phones
from leads import dialer
from leads.models import Lead
from leads.permissions import can

from portal.data import IsClient, own_leads

from . import consent, inbound, provider
from .models import TelCall, TextConsent


class StatusView(APIView):
    """Is calling and texting connected, and in which mode? Staff only. The Owner also sees which settings are missing."""

    def get(self, request):
        data = provider.status()
        if request.user.role != Role.OWNER:
            data = {k: data[k] for k in ('mode', 'ready', 'simulated', 'name', 'softphone')}
        return Response(data)


class MyTextsView(APIView):
    """The client's own text-message setting in the portal: shows the wording, and lets them agree or turn texts off.
    Only the client's own records (matched by their sign-in email) can be changed."""

    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def _people(self, user):
        out = []
        for lead in own_leads(user).order_by('id'):
            digits = ''.join(ch for ch in lead.phone if ch.isdigit())
            out.append({'lead_id': lead.lead_id, 'name': lead.name, 'last4': digits[-4:], **consent.summary(lead)})
        return out

    def get(self, request):
        return Response({'wording': consent.WORDING, 'version': consent.VERSION, 'people': self._people(request.user)})

    def post(self, request):
        agree = request.data.get('agree')
        if not isinstance(agree, bool):
            raise ValidationError('Please choose yes or no.')
        lead = own_leads(request.user).filter(lead_id=str(request.data.get('lead_id') or '')).first()
        if not lead:
            raise ValidationError('We couldn’t find that person on your account.')
        consent.record(lead, agree, TextConsent.Source.PORTAL, request)
        return Response({'wording': consent.WORDING, 'version': consent.VERSION, 'people': self._people(request.user)})


class SimulateSmsSerializer(serializers.Serializer):
    lead_id = serializers.CharField(max_length=20)
    body = serializers.CharField(max_length=1000)


class SimulateSmsView(APIView):
    """Test tool: pretend a client just texted us. Only the Owner, only while TWILIO_MODE=fake and DEBUG is on (never on a live server)."""

    def post(self, request):
        if not settings.DEBUG or provider.mode() != 'fake' or request.user.role != Role.OWNER:
            raise Http404
        s = SimulateSmsSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        lead = Lead.objects.filter(lead_id=s.validated_data['lead_id']).first()
        if not lead:
            raise ValidationError('We couldn’t find that lead.')
        result, _ = inbound.receive(lead.phone, s.validated_data['body'], request)
        audit.record(request, 'sms.simulate', 'Simulated an incoming text (test tool)', f'{lead.lead_id} · {result}', result='alert')
        return Response({'result': result}, status=status.HTTP_201_CREATED)


def _call_json(c):
    return {'id': str(c.id), 'status': c.status, 'simulated': c.simulated, 'seconds': c.seconds, 'minutes': c.minutes, 'last4': c.last4,
            'on_hold': bool(c.held_at), 'hold_seconds': c.hold_seconds}


class CallStartSerializer(serializers.Serializer):
    lead_id = serializers.CharField(max_length=20)
    which = serializers.ChoiceField(choices=['main', 'alt'], default='main')


class CallStartView(APIView):
    """Start a call to a lead from the in-browser phone. The server picks the number from the lead (the browser never sends one)
    and applies the Dialer's rules: a lead this person may call, who agreed to calls and is not on do-not-call."""

    def post(self, request):
        s = CallStartSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        dialer.need_call(request.user)
        lead = dialer._base(request.user).filter(lead_id=s.validated_data['lead_id'].upper()).first()
        if not lead or not can(request.user, 'call', lead):
            raise ValidationError('That lead can\u2019t be called by you right now.')
        if not phones.can_see_full():
            raise ValidationError('This number is hidden for your team, so it can\u2019t be called from here.')
        which = s.validated_data['which']
        number = lead.alt_phone if which == 'alt' else lead.phone
        if not number:
            raise ValidationError('There is no alternate number for this lead.')
        try:
            info = provider.start_call(number)
        except provider.ProviderError as err:
            raise ValidationError(str(err))
        digits = ''.join(ch for ch in number if ch.isdigit())
        call = TelCall.objects.create(lead=lead, by=request.user, which=which, last4=digits[-4:], simulated=info['simulated'], provider_sid=info['sid'])
        audit.record(request, 'call.start', 'Started a call from the browser phone', f'{lead.lead_id} \u00b7 {lead.name}')
        return Response(_call_json(call), status=status.HTTP_201_CREATED)


def _own_call(request, call_id):
    call = TelCall.objects.filter(pk=call_id, by=request.user).first()
    if not call:
        raise Http404
    return call


class CallAnsweredView(APIView):
    """The client picked up (in the simulator, the test button; with real calls, Twilio tells us)."""

    def post(self, request, call_id):
        call = _own_call(request, call_id)
        if call.status != TelCall.Status.RINGING:
            raise ValidationError('This call is not ringing.')
        if not call.simulated:
            raise ValidationError('Real calls are marked answered by the phone provider.')
        call.status, call.answered_at = TelCall.Status.CONNECTED, timezone.now()
        call.save(update_fields=['status', 'answered_at'])
        return Response(_call_json(call))


class CallEndView(APIView):
    """Hang up (or give up while it is ringing). The length is measured here, from the time it was answered."""

    def post(self, request, call_id):
        call = _own_call(request, call_id)
        if call.ended_at:
            return Response(_call_json(call))
        call.ended_at = timezone.now()
        call.status = TelCall.Status.ENDED if call.answered_at else TelCall.Status.NO_ANSWER
        _release_hold(call, call.ended_at)
        call.save(update_fields=['ended_at', 'status', 'held_at', 'hold_seconds'])
        audit.record(request, 'call.end', f'Ended a browser-phone call ({call.get_status_display().lower()}, {call.seconds} s)', f'{call.lead.lead_id} \u00b7 {call.lead.name}')
        return Response(_call_json(call))


def _release_hold(call, at):
    if call.held_at:
        call.hold_seconds += max(0, int((at - call.held_at).total_seconds()))
        call.held_at = None


def _live_call(request, call_id):
    call = _own_call(request, call_id)
    if call.status != TelCall.Status.CONNECTED or call.ended_at:
        raise ValidationError('This works only while the call is connected.')
    return call


class CallHoldView(APIView):
    """Put the client on hold, or bring them back ({'on': true|false}). The server keeps the time on hold."""

    def post(self, request, call_id):
        call = _live_call(request, call_id)
        on = request.data.get('on') in (True, 'true', '1', 1)
        if on == bool(call.held_at):
            return Response(_call_json(call))
        try:
            provider.call_control(call, 'hold' if on else 'resume')
        except provider.ProviderError as err:
            raise ValidationError(str(err))
        now = timezone.now()
        if on:
            call.held_at = now
        else:
            _release_hold(call, now)
        call.save(update_fields=['held_at', 'hold_seconds'])
        return Response(_call_json(call))


KEYPAD = set('0123456789*#')


class CallDigitsView(APIView):
    """Keypad tones on a connected call (an IRS or bank phone menu, an extension). The digits are passed on and never saved or logged:
    they can be an account number."""

    def post(self, request, call_id):
        call = _live_call(request, call_id)
        digits = str(request.data.get('digits', ''))
        if not 1 <= len(digits) <= 20 or not set(digits) <= KEYPAD:
            raise ValidationError('Use the keypad: 0 to 9, * and #.')
        if call.held_at:
            raise ValidationError('Take the call off hold first.')
        try:
            provider.call_control(call, 'digits', digits)
        except provider.ProviderError as err:
            raise ValidationError(str(err))
        return Response({'ok': True})
