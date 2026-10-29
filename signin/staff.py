"""The Owner's staff list: see everyone and add staff by email and role."""
from django.db.models import Max, Q
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role

from .log import log_event
from .models import AuthEvent

# Roles the Owner can give when adding staff (the prototype's Team accounts form):
# never another Owner, and clients join through the portal, not here.
STAFF_ROLES = [r for r in Role if r not in (Role.OWNER, Role.CLIENT)]


class IsOwner(BasePermission):
    message = 'Only the Owner can manage team accounts.'

    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) == Role.OWNER


class AddStaffSerializer(serializers.Serializer):
    email = serializers.EmailField()
    full_name = serializers.CharField(max_length=150, trim_whitespace=True)
    role = serializers.ChoiceField(choices=[(r.value, r.label) for r in STAFF_ROLES])

    def validate_email(self, value):
        value = value.strip().lower()
        if Profile.objects.filter(email=value).exists():
            raise serializers.ValidationError('This email is already on the team list.')
        return value

    def validate_full_name(self, value):
        if len(value) < 2:
            raise serializers.ValidationError('Enter the full name.')
        return value


def staff_json(p, last_sign_in=None):
    return {
        'id': p.id, 'full_name': p.full_name, 'email': p.email, 'role': p.role, 'role_label': p.get_role_display(),
        'status': p.status, 'status_label': p.get_status_display(), 'google_linked': bool(p.google_sub),
        # How they sign in: Google + emailed code (None until their first sign-in).
        'sign_in': 'google' if p.google_sub else None,
        'invited_by': p.invited_by.full_name if p.invited_by else None, 'created_at': p.created_at,
        'last_sign_in': last_sign_in, 'authenticator': hasattr(p, 'totp') and p.totp.confirmed_at is not None,
    }


class StaffView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        last = dict(AuthEvent.objects.filter(kind=AuthEvent.Kind.SIGNED_IN, profile__isnull=False)
                    .values_list('profile').annotate(at=Max('at')))
        people = Profile.objects.filter(~Q(role=Role.CLIENT)).select_related('invited_by', 'totp').order_by('status', 'full_name')
        return Response({
            'staff': [staff_json(p, last.get(p.id)) for p in people],
            'roles': [{'key': r.value, 'label': r.label} for r in STAFF_ROLES],
        })

    def post(self, request):
        s = AddStaffSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        profile = Profile.objects.create(
            email=s.validated_data['email'], full_name=s.validated_data['full_name'],
            role=s.validated_data['role'], status=Profile.Status.INVITED, invited_by=request.user,
        )
        log_event(request, AuthEvent.Kind.STAFF_ADDED, email=profile.email, profile=profile,
                  detail=f'{profile.get_role_display()} · added by {request.user.full_name}')
        return Response(staff_json(profile), status=status.HTTP_201_CREATED)
