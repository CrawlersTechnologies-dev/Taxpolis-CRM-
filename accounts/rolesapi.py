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


def role_json(role):
    stand_in = Profile(role=role)
    shipped = permcatalog.defaults(role) if role != Role.OWNER else permcatalog.everything()
    values = effective(stand_in)
    members = list(Profile.objects.filter(role=role).exclude(status=Profile.Status.DEACTIVATED)
                   .order_by('full_name').values_list('full_name', flat=True))
    return {
        'key': role.value, 'label': role.label, 'description': permcatalog.ROLE_DESCRIPTIONS.get(role, ''),
        'locked': role == Role.OWNER, 'values': values,
        'changed': [k for k in values if values[k] != shipped.get(k)],
        'member_count': len(members), 'members': members[:4],
    }


class RolesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        roles = [Role.OWNER] + permcatalog.EDITABLE_ROLES
        return Response({'catalog': permcatalog.catalog_json(), 'roles': [role_json(r) for r in roles]})


class ChangeSerializer(serializers.Serializer):
    changes = serializers.DictField()


def _editable(role):
    if role == Role.OWNER:
        raise ValidationError('The Owner always has every permission and can’t be changed.')
    if role not in permcatalog.EDITABLE_ROLES:
        raise ValidationError('This role can’t be edited.')


def _check_not_locked_out(role, values):
    stand_in = Profile(role=role)
    stand_in._effective_permissions = values
    if not nav_for(stand_in):
        raise ValidationError('That would leave this role with no screens to open.')


class RoleView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, role):
        try:
            role = Role(role)
        except ValueError:
            raise ValidationError('Unknown role.')
        _editable(role)
        changes = ChangeSerializer(data=request.data)
        changes.is_valid(raise_exception=True)
        new = changes.validated_data['changes']
        bad = [k for k, v in new.items() if not valid(k, v)]
        if bad or not new:
            raise ValidationError('Unknown permission or value: ' + ', '.join(bad) if bad else 'Nothing to change.')
        with transaction.atomic():
            row, _ = RolePermissions.objects.select_for_update().get_or_create(role=role)
            before = effective(Profile(role=role))
            after = {**before, **new}
            _check_not_locked_out(role, after)
            shipped = permcatalog.defaults(role)
            row.changes = {k: v for k, v in after.items() if v != shipped[k]}
            row.updated_by = request.user
            row.save()
            for key, value in new.items():
                if before[key] != value:
                    audit.record(request, 'role.permission', 'Changed a role permission',
                                 f'{role.label} · {_label(key)}: {_show(before[key])} → {_show(value)}')
        return Response(role_json(role))


class RoleResetView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, role):
        try:
            role = Role(role)
        except ValueError:
            raise ValidationError('Unknown role.')
        _editable(role)
        with transaction.atomic():
            RolePermissions.objects.filter(role=role).delete()
            audit.record(request, 'role.reset', 'Reset a role to its defaults', role.label)
        return Response(role_json(role))
