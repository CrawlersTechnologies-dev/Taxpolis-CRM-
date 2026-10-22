from rest_framework.response import Response
from rest_framework.views import APIView


class MeView(APIView):
    """Who is signed in, and with which role. Needs a valid Supabase token."""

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
        })
