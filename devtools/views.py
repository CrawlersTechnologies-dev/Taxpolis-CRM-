"""Testing aid: the Owner opens the app as a sample team member or a sample client.

Off unless DJANGO_DEBUG is true AND DEV_VIEW_AS is true in backend/.env, and only from this computer.
It only works for the sample people (@demo.taxpolis.test), never for real staff or the Owner,
and every use is written to the audit log as an alert.
"""
from django.conf import settings
from django.http import Http404
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from leads.models import Lead
from portal.auth import client_profile
from seeding.core import DEMO_DOMAIN, is_demo_email
from signin.tokens import issue_token

LOOPBACK = {'127.0.0.1', '::1'}
AMR = ['dev_view_as']


def _allowed(request):
    on = settings.DEBUG and getattr(settings, 'DEV_VIEW_AS', False) and request.META.get('REMOTE_ADDR') in LOOPBACK
    owner = getattr(request.user, 'role', None) == Role.OWNER and not is_demo_email(request.user.email)
    if not on or not owner:
        raise Http404()  # looks like any unknown address


class PeopleView(APIView):
    def get(self, request):
        _allowed(request)
        staff = Profile.objects.filter(email__iendswith='@' + DEMO_DOMAIN).exclude(role=Role.CLIENT).order_by('role', 'full_name')
        clients = []
        for lead in Lead.objects.filter(email_key__endswith='@' + DEMO_DOMAIN, case__isnull=False).order_by('lead_id')[:8]:
            p = client_profile(lead.email_key)
            if p:
                clients.append({'id': p.id, 'name': p.full_name, 'role': 'client', 'role_label': 'Client'})
        return Response({'people': [{'id': p.id, 'name': p.full_name, 'role': p.role, 'role_label': p.get_role_display()} for p in staff] + clients})


class ViewAsView(APIView):
    def post(self, request):
        _allowed(request)
        target = Profile.objects.filter(pk=request.data.get('profile_id')).first()
        if not target or not is_demo_email(target.email) or not target.can_sign_in:
            return Response({'detail': 'Only sample people can be opened this way.'}, status=400)
        token, expires = issue_token(target, aal='aal1' if target.role == Role.CLIENT else 'aal2', amr=AMR)
        audit.record(request, 'dev.view_as', 'Owner opened the app as a sample ' + target.role, record=target.full_name, result='alert')
        return Response({'token': token, 'expires_at': expires.isoformat()})
