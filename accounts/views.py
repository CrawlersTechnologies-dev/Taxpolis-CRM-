from django.http import Http404
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .navigation import HOME_SCREEN, SCREEN_LABELS, can_open, sidebar_for


class MeView(APIView):
    """Who is signed in, their role and sidebar. Needs a valid Supabase token."""

    def get(self, request):
        profile = request.user
        aal = request.auth.get('aal')
        return Response({
            'id': str(profile.supabase_user_id),
            'email': profile.email,
            'full_name': profile.full_name,
            'role': profile.role,
            'role_label': profile.get_role_display(),
            'is_staff_member': profile.is_staff_member,
            # aal2 = signed in with password + authenticator code (step 6).
            'aal': aal,
            'two_factor_done': aal == 'aal2',
            'home': HOME_SCREEN[profile.role],
            'sidebar': sidebar_for(profile.role),
        })


class ScreenView(APIView):
    """Open one screen. The server refuses screens the role may not open,
    whatever the browser's sidebar shows. Real screen data comes later."""

    def get(self, request, screen):
        if screen not in SCREEN_LABELS:
            raise Http404
        if not can_open(request.user.role, screen):
            raise PermissionDenied('Your role can’t open this screen.')
        return Response({'screen': screen, 'label': SCREEN_LABELS[screen]})
