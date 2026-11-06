"""Admin -> Who sees what. Owner only. Changing a rule is written to the audit log."""
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from signin.staff import IsOwner

from . import rules

LABELS = dict(Role.choices)


def snapshot():
    teams = [{'role': t, 'label': LABELS[t], 'people': Profile.objects.filter(role=t).exclude(status=Profile.Status.DEACTIVATED).count()} for t in rules.TEAM_KEYS]
    closed = rules.closed_settings()
    staff = Profile.objects.exclude(role__in=[Role.OWNER, Role.CLIENT]).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')
    return {
        'teams': teams,
        'fee': {'settings': rules.fee_settings(), 'locks': rules.FEE_LOCK},
        'closed': {**closed, 'modes': rules.CLOSED_MODES, 'graces': rules.GRACE_DAYS,
                   'staff': [{'id': p.pk, 'name': p.full_name, 'role': LABELS[p.role]} for p in staff]},
        'irs': {'settings': rules.irs_settings(), 'modes': rules.IRS_MODES},
        'inhouse': {'settings': rules.inhouse_settings(), 'modes': rules.INHOUSE_MODES, 'roles': [{'role': r.value, 'label': LABELS[r.value]} for r in rules.INHOUSE_ROLES]},
    }


class VisibilityView(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        d = request.data
        try:
            if 'fee' in d:
                rules.save_fees(d['fee'], request.user)
                audit.record(request, 'admin.visibility', 'Changed who sees clients\' fees', 'fee')
            if 'closed' in d:
                rules.save_closed(d['closed'], request.user)
                audit.record(request, 'admin.visibility', 'Changed who sees closed cases', 'closed')
            if 'irs' in d:
                rules.save_irs(d['irs'], request.user)
                audit.record(request, 'admin.visibility', 'Changed who can update IRS status', 'irs')
            if 'inhouse' in d:
                rules.save_inhouse(d['inhouse'], request.user)
                audit.record(request, 'admin.visibility', 'Changed who sees in-house tickets', 'inhouse')
        except ValueError as err:
            return Response({'detail': str(err)}, status=http.HTTP_400_BAD_REQUEST)
        return Response(snapshot())
