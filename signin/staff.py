"""The Owner's staff list: see everyone and add staff by email and role."""
from django.db.models import Max, Q
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts import permcatalog
from accounts.models import CustomRole, Profile, Role
from audit import core as audit
from work.models import Notification

from . import handover
from .log import log_event
from .models import AuthEvent

# Roles the Owner can give when adding staff (the prototype's Team accounts form):
# never another Owner, and clients join through the portal, not here.
STAFF_ROLES = [r for r in Role if r not in (Role.OWNER, Role.CLIENT)]


def role_choices():
    """Every role the Owner can give: the built-in staff roles, then the custom roles made on Roles & permissions."""
    return [{'key': r.value, 'label': r.label, 'base': r.value} for r in STAFF_ROLES] +         [{'key': c.key, 'label': c.label, 'custom': True, 'base': c.base, 'base_label': Role(c.base).label} for c in CustomRole.objects.all()]


def parse_role(key, allow_owner=False):
    """A role key from the form as (built-in role, custom role or None). Raises ValidationError for anything else.
    allow_owner: only when adding a new account, so the Owner can add a second (backup) Owner."""
    key = str(key or '')
    if allow_owner and key == Role.OWNER:
        return Role.OWNER, None
    if key.startswith('custom') and key[6:].isdigit():
        custom = CustomRole.objects.filter(pk=key[6:]).first()
        if custom:
            return Role(custom.base), custom
    elif key in {r.value for r in STAFF_ROLES}:
        return Role(key), None
    raise serializers.ValidationError({'role': 'Choose a role.'})


def role_label(p):
    if p.custom_role_id:
        return p.custom_role.label
    return permcatalog.lead_label(p.role) if p.team_lead and p.role in permcatalog.TEAM_LEADS else p.get_role_display()


class IsOwner(BasePermission):
    message = 'Only the Owner can manage team accounts.'

    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) == Role.OWNER


class AddStaffSerializer(serializers.Serializer):
    email = serializers.EmailField()
    full_name = serializers.CharField(max_length=150, trim_whitespace=True)
    role = serializers.CharField(max_length=20)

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
        'id': p.id, 'full_name': p.full_name, 'email': p.email, 'role': p.custom_role.key if p.custom_role_id else p.role, 'role_label': role_label(p),
        'custom_role': bool(p.custom_role_id), 'team_lead': p.team_lead, 'can_lead': p.role in permcatalog.TEAM_LEADS and not p.custom_role_id,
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
            'roles': role_choices(),
        })

    def post(self, request):
        s = AddStaffSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        base, custom = parse_role(s.validated_data['role'], allow_owner=True)
        profile = Profile.objects.create(
            email=s.validated_data['email'], full_name=s.validated_data['full_name'],
            role=base, custom_role=custom, status=Profile.Status.INVITED, invited_by=request.user,
        )
        log_event(request, AuthEvent.Kind.STAFF_ADDED, email=profile.email, profile=profile,
                  detail=f'{role_label(profile)} · added by {request.user.full_name}')
        if base == Role.OWNER:
            audit.record(request, 'staff.owner_added', 'Added a second Owner (Admin) with full access', profile.email, result='alert')
        return Response(staff_json(profile), status=status.HTTP_201_CREATED)


class TeamLeadView(APIView):
    """The Owner makes an Agent, Support or Billing person a team lead (extra access), or takes it away again."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        person = Profile.objects.filter(pk=profile_id).exclude(role__in=(Role.OWNER, Role.CLIENT)).first()
        if not person:
            return Response({'detail': 'Person not found.'}, status=status.HTTP_404_NOT_FOUND)
        on = request.data.get('on')
        if not isinstance(on, bool):
            return Response({'detail': 'Say whether to make them a team lead or not.'}, status=status.HTTP_400_BAD_REQUEST)
        if person.role not in permcatalog.TEAM_LEADS:
            return Response({'detail': 'Only Agents, Support and Billing people can be team leads.'}, status=status.HTTP_400_BAD_REQUEST)
        if on and person.custom_role_id:
            return Response({'detail': f'{person.full_name} has a custom role ({person.custom_role.label}). Change its switches on Roles & permissions instead.'}, status=status.HTTP_400_BAD_REQUEST)
        if on and person.status == Profile.Status.DEACTIVATED:
            return Response({'detail': 'This account is deactivated.'}, status=status.HTTP_400_BAD_REQUEST)
        if person.team_lead != on:
            person.team_lead = on
            person.save(update_fields=['team_lead', 'updated_at'])
            label = permcatalog.lead_label(person.role)
            audit.record(request, 'staff.team_lead', 'Made a team lead' if on else 'Removed a team lead', f'{person.full_name} · {label}')
            Notification.objects.create(recipient=person, text=f'You are now {label}. You have extra access.' if on else 'You are no longer a team lead.')
        return Response(staff_json(person))


def _target(profile_id):
    """The staff member the Owner is changing: never an Owner (including themselves) and never a client."""
    return Profile.objects.filter(pk=profile_id).exclude(role__in=(Role.OWNER, Role.CLIENT)).first()


def _other_owner(request, profile_id):
    """Another Owner account the signed-in Owner may switch off or on again: never themselves, and never the last active Owner
    (so the CRM can't be left without an Admin)."""
    person = Profile.objects.filter(pk=profile_id, role=Role.OWNER).exclude(pk=request.user.pk).first()
    return person


def _holding(p):
    """What this person is still holding, so the Owner can hand it over."""
    from cases.models import Case
    from leads.models import Lead
    from work.models import Task
    closed = ('closed',)
    return {'leads': Lead.objects.filter(owner=p).exclude(status__in=('client', 'dnc', 'not_interested', 'wrong')).count(),
            'cases': Case.objects.exclude(status__in=closed).filter(Q(agent=p) | Q(review_cpa=p) | Q(exec_cpa=p)).count(),
            'tasks': Task.objects.filter(assignee=p, done=False).count()}


def _holding_info(p):
    return {'holding': handover.holding(p), 'targets': [{'id': t.id, 'name': t.full_name} for t in handover.targets(p)]}


class StaffHoldingView(APIView):
    """What this person still holds and who could take it over (the Edit and Deactivate windows ask before saving)."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request, profile_id):
        person = _target(profile_id)
        if not person:
            return Response({'detail': 'Person not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_holding_info(person))


class EditStaffSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150, trim_whitespace=True, required=False)
    role = serializers.CharField(max_length=20, required=False)

    def validate_full_name(self, value):
        if len(value) < 2:
            raise serializers.ValidationError('Enter the full name.')
        return value


class StaffDetailView(APIView):
    """The Owner changes a staff member's name or role. The email cannot change: it is what their Google sign-in is matched to."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def patch(self, request, profile_id):
        person = _target(profile_id)
        if not person:
            return Response({'detail': 'Person not found.'}, status=status.HTTP_404_NOT_FOUND)
        s = EditStaffSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        if not d:
            return Response({'detail': 'Nothing to change.'}, status=status.HTTP_400_BAD_REQUEST)
        changes = []
        choice = None
        if 'role' in d:
            base_new, _c = parse_role(d['role'])
            if base_new != person.role and handover.total(person):  # leaving their team: their open work needs a new home first
                choice, why = handover.check(person, request.data.get('handover'))
                if why:
                    return Response({'detail': why, 'code': 'handover_required', **_holding_info(person)}, status=status.HTTP_400_BAD_REQUEST)
        if 'full_name' in d and d['full_name'] != person.full_name:
            changes.append(f'name {person.full_name} → {d["full_name"]}')
            person.full_name = d['full_name']
        if 'role' in d:
            base, custom = parse_role(d['role'])
            if (base, custom and custom.pk) != (person.role, person.custom_role_id):
                old = role_label(person)
                person.role, person.custom_role = base, custom
                if person.role not in permcatalog.TEAM_LEADS or custom:
                    person.team_lead = False  # a team lead's extra access belongs to Agent, Support and Billing only (not custom roles)
                changes.append(f'role {old} → {role_label(person)}')
        if changes:
            moved = handover.hand_over(person, choice, request.user, request) if choice else None  # before the role changes, while their team is still known
            person.save()
            audit.record(request, 'staff.edit', 'Changed a team account: ' + '; '.join(changes), person.email)
            if 'role' in d and any(c.startswith('role') for c in changes):
                Notification.objects.create(recipient=person, text=f'Your role is now {role_label(person)}.')
        body = staff_json(person)
        body['holding'] = _holding(person) if any(c.startswith('role') for c in changes) else None
        body['handed_over_to'] = moved
        return Response(body)


class DeactivateStaffView(APIView):
    """Switch a person's access off. Their sign-in and any open session stop working at once. Nothing is deleted: their history stays."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        person = _target(profile_id) or _other_owner(request, profile_id)
        if not person:
            return Response({'detail': 'Person not found.'}, status=status.HTTP_404_NOT_FOUND)
        if person.status == Profile.Status.DEACTIVATED:
            return Response({'detail': 'This account is already deactivated.'}, status=status.HTTP_400_BAD_REQUEST)
        if person.role == Role.OWNER and not Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE).exclude(pk=person.pk).exists():
            return Response({'detail': 'This is the only active Owner. Add another Owner first.'}, status=status.HTTP_400_BAD_REQUEST)
        reason = str(request.data.get('reason') or '').strip()[:200]
        moved = None
        if handover.total(person):  # nobody is switched off while still holding open leads, cases or tasks
            choice, why = handover.check(person, request.data.get('handover'))
            if why:
                return Response({'detail': why, 'code': 'handover_required', **_holding_info(person)}, status=status.HTTP_400_BAD_REQUEST)
            moved = handover.hand_over(person, choice, request.user, request)
        person.status, person.team_lead = Profile.Status.DEACTIVATED, False
        person.save(update_fields=['status', 'team_lead', 'updated_at'])
        audit.record(request, 'staff.deactivate', 'Deactivated a team account' + (f': {reason}' if reason else ''), person.email, result='alert')
        body = staff_json(person)
        body['holding'] = _holding(person)
        body['handed_over_to'] = moved
        return Response(body)


class ReactivateStaffView(APIView):
    """Give a deactivated person their access back (Active if they have signed in before, otherwise Invited)."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, profile_id):
        person = _target(profile_id) or _other_owner(request, profile_id)
        if not person:
            return Response({'detail': 'Person not found.'}, status=status.HTTP_404_NOT_FOUND)
        if person.status != Profile.Status.DEACTIVATED:
            return Response({'detail': 'This account is not deactivated.'}, status=status.HTTP_400_BAD_REQUEST)
        person.status = Profile.Status.ACTIVE if person.google_sub else Profile.Status.INVITED
        person.save(update_fields=['status', 'updated_at'])
        audit.record(request, 'staff.reactivate', 'Reactivated a team account', person.email)
        return Response(staff_json(person))
