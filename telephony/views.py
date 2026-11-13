from django.conf import settings
from django.http import Http404
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from leads.models import Lead

from . import inbound, provider


class StatusView(APIView):
    """Is calling and texting connected, and in which mode? Staff only. The Owner also sees which settings are missing."""

    def get(self, request):
        data = provider.status()
        if request.user.role != Role.OWNER:
            data = {k: data[k] for k in ('mode', 'ready', 'simulated', 'name')}
        return Response(data)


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
