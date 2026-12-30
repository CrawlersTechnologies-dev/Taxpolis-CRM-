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
    current, copy, email_copy = phones.modes(), phones.copies(), phones.email_copies()
    return {'teams': [{'role': role, 'label': label, 'mode': current[role], 'example': phones.mask(EXAMPLE, current[role]), 'default': phones.DEFAULTS[role] == current[role],
                       'copy': copy[role], 'copy_default': phones.COPY_DEFAULTS.get(role, False) == copy[role], 'email_copy': email_copy[role]}
                      for role, label in phones.TEAMS],
            'modes': [{'key': k, 'label': l} for k, l in phones.MODES]}


class PhoneVisibilityView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        role, mode, copy, email_copy = request.data.get('role'), request.data.get('mode'), request.data.get('copy'), request.data.get('email_copy')
        label = dict(phones.TEAMS).get(role)
        if not label or (mode is None and copy is None and email_copy is None) or (mode is not None and mode not in dict(phones.MODES)) \
                or (copy is not None and not isinstance(copy, bool)) or (email_copy is not None and not isinstance(email_copy, bool)):
            return Response({'detail': 'Pick a team and what it should see or be allowed to copy.'}, status=http.HTTP_400_BAD_REQUEST)
        row, _ = PhoneVisibility.objects.get_or_create(role=role, defaults={'mode': phones.modes()[role], 'updated_by': request.user})
        if mode is not None:
            row.mode = mode
            audit.record(request, 'admin.phone_visibility', f'{label} now see client mobile numbers as: {dict(phones.MODES)[mode]}')
        if copy is not None:
            row.copy_ok = copy
            audit.record(request, 'admin.phone_copy', f'{label} {"can now" if copy else "can no longer"} copy client mobile numbers out of the CRM')
        if email_copy is not None:
            row.email_copy_ok = email_copy
            audit.record(request, 'admin.email_copy', f'{label} {"can now" if email_copy else "can no longer"} copy client email addresses out of the CRM')
        row.updated_by = request.user
        row.save()
        return Response(snapshot())
