from rest_framework.permissions import BasePermission


class TwoFactorForStaff(BasePermission):
    """Staff need a two-factor (aal2) token for everything except /api/me.

    Supabase marks a token "aal2" only after the authenticator code is
    verified. Clients are not covered by this rule.
    """

    message = 'Two-factor sign-in is required for staff. Enter your authenticator code.'
    code = 'two_factor_required'

    def has_permission(self, request, view):
        if not getattr(request.user, 'is_staff_member', False):
            return True
        return two_factor_done(request)


def two_factor_done(request):
    return bool(request.auth) and request.auth.get('aal') == 'aal2'
