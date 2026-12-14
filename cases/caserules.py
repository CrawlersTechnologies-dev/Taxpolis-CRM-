"""Admin → Case rules: switches the Owner controls for how cases move. Owner only.

Questionnaire: by default a new client's case waits for the completed questionnaire before the staff steps. The Owner can turn that off here
(and on again). Until the Owner chooses, STAFF_NEEDS_QUESTIONNAIRE in the server's .env decides. Returning clients (with old file numbers) never wait.
"""
from django.conf import settings
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from .models import CaseRules


def current():
    return CaseRules.objects.get_or_create(pk=1)[0]


def questionnaire_required():
    """Does a new client's case have to wait for the completed questionnaire?"""
    chosen = CaseRules.objects.filter(pk=1).values_list('questionnaire_required', flat=True).first()
    return settings.STAFF_NEEDS_QUESTIONNAIRE if chosen is None else chosen


def snapshot():
    r = current()
    return {'questionnaire_required': questionnaire_required(), 'chosen': r.questionnaire_required is not None, 'default': bool(settings.STAFF_NEEDS_QUESTIONNAIRE),
            'changed_by': r.changed_by.full_name if r.changed_by else '', 'changed_at': r.changed_at}


class CaseRulesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        on = request.data.get('questionnaire_required')
        if not isinstance(on, bool):
            return Response({'detail': 'Say whether the questionnaire is required.'}, status=http.HTTP_400_BAD_REQUEST)
        r = current()
        was = questionnaire_required()
        r.questionnaire_required, r.changed_by, r.changed_at = on, request.user, timezone.now()
        r.save()
        audit.record(request, 'admin.case_rules', 'Questionnaire is now ' + ('required before the staff steps' if on else 'not required before the staff steps'),
                     'Questionnaire rule' + ('' if was != on else ' (no change)'))
        return Response(snapshot())
