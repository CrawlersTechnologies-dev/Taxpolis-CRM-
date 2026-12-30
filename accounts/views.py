from django.http import Http404
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import permcatalog, phones
from .navigation import SCREENS, can_open, home_screen, screen_info, sidebar_for
from .permissions import two_factor_done


class MeView(APIView):
    """Who is signed in, their role and sidebar. Needs a valid login token.

    Open before two-factor too, so the app knows to ask for the code; the
    sidebar stays empty until then.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = request.user
        done = two_factor_done(request)
        required = profile.is_staff_member and not done
        return Response({
            'profile_id': profile.id,
            'email': profile.email,
            'full_name': profile.full_name,
            'role': profile.role,
            'role_label': profile.custom_role.label if profile.custom_role_id else permcatalog.lead_label(profile.role) if profile.team_lead and profile.role in permcatalog.TEAM_LEADS else profile.get_role_display(),
            'team_lead': profile.team_lead,
            'phone_copy': phones.may_copy(profile),
            'email_copy': phones.may_copy_email(profile),
            'is_staff_member': profile.is_staff_member,
            'aal': request.auth.get('aal'),
            'two_factor_done': done,
            'two_factor_required': required,
            'home': None if required else home_screen(profile),
            'sidebar': [] if required else sidebar_for(profile),
        })


class ScreenView(APIView):
    """Open one screen: its heading, description and tabs for this role.
    The server refuses screens the role may not open, whatever the browser's
    sidebar shows. Each screen's data comes with its phase."""

    allow_clients = True  # the screen list is checked per role, so a client only gets the portal

    def get(self, request, screen):
        if screen not in SCREENS:
            raise Http404
        if not can_open(request.user, screen):
            raise PermissionDenied('Your role can’t open this screen.')
        return Response(screen_info(request.user, screen))
