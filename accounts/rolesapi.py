"""The Roles & permissions screen: the Owner reads and changes what each role may do."""
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from . import permcatalog
from .models import Profile, Role, RolePermissions
from .navigation import nav_for
from .roleperms import effective, valid


def _show(value):
    return 'on' if value is True else 'off' if value is False else str(value)


def _label(key):
    return permcatalog.KEYS[key][1]


def shipped_for(role, lead):
    if role == Role.OWNER:
        return permcatalog.everything()
    shipped = permcatalog.defaults(role)
    return {**shipped, **permcatalog.TEAM_LEADS[role][1]} if lead else shipped


def role_json(role, lead=False):
    stand_in = Profile(role=role, team_lead=lead)
    shipped = shipped_for(role, lead)
    values = effective(stand_in)
    members = list(Profile.objects.filter(role=role, team_lead=lead).exclude(status=Profile.Status.DEACTIVATED)
                   .order_by('full_name').values_list('full_name', flat=True))
    if lead:
        return {'key': permcatalog.lead_key(role.value), 'label': permcatalog.lead_label(role),
                'description': f'A {role.label.lower()} person the Owner made a team lead. Everything the {role.label} role has, plus extra access.',
                'locked': False, 'values': values, 'changed': [k for k in values if values[k] != shipped.get(k)], 'member_count': len(members), 'members': members[:4], 'team_lead_of': role.value}
    return {
        'key': role.value, 'label': role.label, 'description': permcatalog.ROLE_DESCRIPTIONS.get(role, ''),
        'locked': role == Role.OWNER, 'values': values,
        'changed': [k for k in values if values[k] != shipped.get(k)],
        'member_count': len(members), 'members': members[:4],
    }


class RolesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        out = [role_json(Role.OWNER)]
        for r in permcatalog.EDITABLE_ROLES:
            out.append(role_json(r))
            if r in permcatalog.TEAM_LEADS:
                out.append(role_json(r, lead=True))  # the team lead role sits right under its team
        return Response({'catalog': permcatalog.catalog_json(), 'roles': out})


class ChangeSerializer(serializers.Serializer):
    changes = serializers.DictField()


def resolve(key):
    """A role key from the screen, like 'caller' or 'caller_lead', as (role, is_team_lead)."""
    lead = key.endswith('_lead')
    try:
        role = Role(key[:-5] if lead else key)
    except ValueError:
        raise ValidationError('Unknown role.')
    if lead and role not in permcatalog.TEAM_LEADS:
        raise ValidationError('Unknown role.')
    return role, lead


def _editable(role):
    if role == Role.OWNER:
        raise ValidationError('The Owner always has every permission and can’t be changed.')
    if role not in permcatalog.EDITABLE_ROLES:
        raise ValidationError('This role can’t be edited.')


def _check_not_locked_out(role, values, lead=False):
    stand_in = Profile(role=role, team_lead=lead)
    stand_in._effective_permissions = values
    if not [s for _, screens in nav_for(stand_in) for s in screens if s != 'inhouse']:  # In-house tickets are always open, so they don't count
        raise ValidationError('That would leave this role with no screens to open.')


class RoleView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, role):
        role, lead = resolve(role)
        _editable(role)
        changes = ChangeSerializer(data=request.data)
        changes.is_valid(raise_exception=True)
        new = changes.validated_data['changes']
        bad = [k for k, v in new.items() if not valid(k, v)]
        if bad or not new:
            raise ValidationError('Unknown permission or value: ' + ', '.join(bad) if bad else 'Nothing to change.')
        with transaction.atomic():
            row, _ = RolePermissions.objects.select_for_update().get_or_create(role=permcatalog.lead_key(role) if lead else role)
            before = effective(Profile(role=role, team_lead=lead))
            after = {**before, **new}
            _check_not_locked_out(role, after, lead)
            # What is stored is only what differs from the starting point: the team's own rules (plus the team lead extras for a team lead).
            base = {**effective(Profile(role=role)), **permcatalog.TEAM_LEADS[role][1]} if lead else permcatalog.defaults(role)
            row.changes = {k: v for k, v in after.items() if v != base[k]}
            row.updated_by = request.user
            row.save()
            for key, value in new.items():
                if before[key] != value:
                    audit.record(request, 'role.permission', 'Changed a role permission',
                                 f'{permcatalog.lead_label(role) if lead else role.label} · {_label(key)}: {_show(before[key])} → {_show(value)}')
        return Response(role_json(role, lead))


class RoleResetView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, role):
        role, lead = resolve(role)
        _editable(role)
        with transaction.atomic():
            RolePermissions.objects.filter(role=permcatalog.lead_key(role) if lead else role).delete()
            audit.record(request, 'role.reset', 'Reset a role to its defaults', permcatalog.lead_label(role) if lead else role.label)
        return Response(role_json(role, lead))
