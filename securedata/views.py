from django.http import Http404
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .permissions import can_use_full_details, lead_for


class SaveSerializer(serializers.Serializer):
    ssn = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    bank_routing = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=20)
    bank_account = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=30)
    bank_name = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=80)


class RevealSerializer(serializers.Serializer):
    field = serializers.CharField(max_length=20)
    reason = serializers.CharField(allow_blank=True, max_length=200)


def get_lead(request, lead_id):
    lead = lead_for(request.user, lead_id)
    if not lead:
        raise Http404  # we don't say whether it exists
    return lead


class ProtectedDetailsView(APIView):
    """GET: what is on file, masked (last 4 digits only). PUT: save or clear details."""

    def get(self, request, lead_id):
        lead = get_lead(request, lead_id)
        return Response(services.summary(lead, request.user, can_use_full_details(request.user)))

    def put(self, request, lead_id):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_use_full_details(request.user))
        s = SaveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.save(lead, request.user, request, s.validated_data)
        return Response(services.summary(lead, request.user, True))


class RevealView(APIView):
    """POST {field, reason}: one full value, in plain text. Logged first; never cached."""

    def post(self, request, lead_id):
        lead = get_lead(request, lead_id)
        services.require_full_access(request.user, can_use_full_details(request.user))
        s = RevealSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        value = services.reveal(lead, s.validated_data['field'], request.user, request, s.validated_data['reason'])
        response = Response({'value': value})
        response['Cache-Control'] = 'no-store'
        return response
