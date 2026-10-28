from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from cases.serializers import CaseDetailSerializer
from cases.views import get_case

from . import services


class StartSerializer(serializers.Serializer):
    summary = serializers.CharField(allow_blank=True, max_length=1000)
    instructions = serializers.CharField(allow_blank=True, max_length=500)


class ContactSerializer(serializers.Serializer):
    channel = serializers.CharField(max_length=20)
    note = serializers.CharField(allow_blank=True, max_length=300)


class SignedSerializer(serializers.Serializer):
    name = serializers.CharField(allow_blank=True, max_length=150)
    via = serializers.CharField(max_length=20)


class _Step(APIView):
    """One step of the signature process. Answers with the refreshed case, like the other case actions."""

    serializer = None

    def run(self, request, case, data):
        raise NotImplementedError

    def post(self, request, case_id):
        case = get_case(request, case_id)
        data = {}
        if self.serializer:
            s = self.serializer(data=request.data)
            s.is_valid(raise_exception=True)
            data = s.validated_data
        self.run(request, case, data)
        return Response(CaseDetailSerializer(get_case(request, case_id)).data)


class StartView(_Step):
    serializer = StartSerializer

    def run(self, request, case, d):
        services.start(request, case, request.user, d['summary'], d['instructions'])


class ContactView(_Step):
    serializer = ContactSerializer

    def run(self, request, case, d):
        services.contact(request, case, request.user, d['channel'], d['note'])


class SignedView(_Step):
    serializer = SignedSerializer

    def run(self, request, case, d):
        services.record_signed(request, case, request.user, d['name'], d['via'])


class VerifyView(_Step):
    def run(self, request, case, d):
        services.verify(request, case, request.user)
