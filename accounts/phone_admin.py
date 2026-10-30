"""The Mobile numbers screen: the Owner chooses what each team sees of clients' phone numbers."""
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from . import phones
from .models import PhoneVisibility

EXAMPLE = '+1 (201) 555-0118'


def snapshot():
    current = phones.modes()
    return {'teams': [{'role': role, 'label': label, 'mode': current[role], 'example': phones.mask(EXAMPLE, current[role]), 'default': phones.DEFAULTS[role] == current[role]}
                      for role, label in phones.TEAMS],
            'modes': [{'key': k, 'label': l} for k, l in phones.MODES]}


class PhoneVisibilityView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        role, mode = request.data.get('role'), request.data.get('mode')
        label = dict(phones.TEAMS).get(role)
        if not label or mode not in dict(phones.MODES):
            return Response({'detail': 'Pick a team and what it should see.'}, status=http.HTTP_400_BAD_REQUEST)
        PhoneVisibility.objects.update_or_create(role=role, defaults={'mode': mode, 'updated_by': request.user})
        audit.record(request, 'admin.phone_visibility', f'{label} now see client mobile numbers as: {dict(phones.MODES)[mode]}')
        return Response(snapshot())
