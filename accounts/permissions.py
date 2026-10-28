from rest_framework.permissions import BasePermission

from .models import Role


class TwoFactorForStaff(BasePermission):
    """Staff need a two-factor (aal2) token for everything except /api/me.

    Our login token says "aal2" only after Google sign-in and the emailed code
    (see signin/tokens.py). Clients are not covered by this rule.
    """

    message = 'Two-factor sign-in is required for staff. Enter your authenticator code.'
    code = 'two_factor_required'

    def has_permission(self, request, view):
        if not getattr(request.user, 'is_staff_member', False):
            return True
        return two_factor_done(request)


class ClientsOnlyWhereAllowed(BasePermission):
    """A client's login token opens nothing that staff screens use.

    Only views that say `allow_clients = True` (the portal, /api/me and the screen list) answer a client.
    Without this, every staff API that forgot to check the role would be open to any client who signs in."""

    message = 'This area is for staff.'

    def has_permission(self, request, view):
        if getattr(request.user, 'role', None) != Role.CLIENT:
            return True
        return bool(getattr(view, 'allow_clients', False))


def two_factor_done(request):
    return bool(request.auth) and request.auth.get('aal') == 'aal2'
