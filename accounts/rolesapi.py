"""The Roles & permissions screen: the Owner reads and changes what each role may do."""
from django.db import transaction
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from . import permcatalog
from .models import CustomRole, Profile, Role, RolePermissions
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


def custom_stand_in(custom):
    stand_in = Profile(role=custom.base, custom_role=custom)
    return stand_in


def custom_json(custom):
    base = Role(custom.base)
    shipped = permcatalog.defaults(base)
    values = effective(custom_stand_in(custom))
    members = list(custom.members.exclude(status=Profile.Status.DEACTIVATED).order_by('full_name').values_list('full_name', flat=True))
    return {'key': custom.key, 'label': custom.label, 'description': custom.description, 'locked': False, 'custom': True,
            'base': base.value, 'base_label': base.label, 'values': values, 'changed': [k for k in values if values[k] != shipped.get(k)],
            'member_count': len(members), 'members': members[:4],
            'all_members': custom.members.count()}  # deactivated accounts too: they must move before the role can go


def get_custom(key):
    """'custom12' -> the CustomRole, or None for a built-in key."""
    if not key.startswith('custom'):
        return None
    custom = CustomRole.objects.filter(pk=key[6:] if key[6:].isdigit() else 0).first()
    if not custom:
        raise ValidationError('Unknown role.')
    return custom


def clean_label(label, desc, skip=None):
    label = ' '.join(str(label or '').split())[:40]
    if len(label) < 2:
        raise ValidationError('Name the role.')
    taken = [r.label for r in Role] + [permcatalog.lead_label(r) for r in permcatalog.TEAM_LEADS] + ['Owner', 'Admin']
    taken += list(CustomRole.objects.exclude(pk=skip.pk if skip else None).values_list('label', flat=True))
    if label.lower() in {t.lower() for t in taken}:
        raise ValidationError('A role with this name already exists.')
    return label, ' '.join(str(desc or '').split())[:200]


class RolesView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        out = [role_json(Role.OWNER)]
        for r in permcatalog.EDITABLE_ROLES:
            out.append(role_json(r))
            if r in permcatalog.TEAM_LEADS:
                out.append(role_json(r, lead=True))  # the team lead role sits right under its team
        out += [custom_json(c) for c in CustomRole.objects.all()]
        return Response({'catalog': permcatalog.catalog_json(), 'roles': out,
                         'bases': [{'key': r.value, 'label': r.label} for r in permcatalog.EDITABLE_ROLES]})

    def post(self, request):
        """New role: a name, a description and the built-in role it starts from. It copies that role's switches as they are now."""
        label, desc = clean_label(request.data.get('label'), request.data.get('description'))
        try:
            base = Role(request.data.get('base'))
        except ValueError:
            raise ValidationError('Choose the role to start from.')
        if base not in permcatalog.EDITABLE_ROLES:
            raise ValidationError('Choose the role to start from.')
        now = effective(Profile(role=base))
        shipped = permcatalog.defaults(base)
        custom = CustomRole.objects.create(label=label, description=desc, base=base, changes={k: v for k, v in now.items() if v != shipped.get(k)},
                                           created_by=request.user, updated_by=request.user)
        audit.record(request, 'role.create', 'Created a role', f'{label} (from {base.label})')
        return Response(custom_json(custom), status=201)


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
        custom = get_custom(role)
        if custom:
            return self.put_custom(request, custom)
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

    def put_custom(self, request, custom):
        changes = ChangeSerializer(data=request.data)
        changes.is_valid(raise_exception=True)
        new = changes.validated_data['changes']
        bad = [k for k, v in new.items() if not valid(k, v)]
        if bad or not new:
            raise ValidationError('Unknown permission or value: ' + ', '.join(bad) if bad else 'Nothing to change.')
        with transaction.atomic():
            custom = CustomRole.objects.select_for_update().get(pk=custom.pk)
            before = effective(custom_stand_in(custom))
            after = {**before, **new}
            _check_not_locked_out(Role(custom.base), after)
            shipped = permcatalog.defaults(Role(custom.base))
            custom.changes = {k: v for k, v in after.items() if v != shipped[k]}
            custom.updated_by = request.user
            custom.save()
            for key, value in new.items():
                if before[key] != value:
                    audit.record(request, 'role.permission', 'Changed a role permission', f'{custom.label} · {_label(key)}: {_show(before[key])} → {_show(value)}')
        return Response(custom_json(custom))

    def patch(self, request, role):
        """Rename a custom role or change its description. Built-in roles keep their names."""
        custom = get_custom(role)
        if not custom:
            raise ValidationError('Built-in roles can’t be renamed.')
        label, desc = clean_label(request.data.get('label', custom.label), request.data.get('description', custom.description), skip=custom)
        if (label, desc) != (custom.label, custom.description):
            audit.record(request, 'role.rename', 'Renamed a role' if label != custom.label else 'Changed a role description',
                         f'{custom.label} → {label}' if label != custom.label else label)
            custom.label, custom.description, custom.updated_by = label, desc, request.user
            custom.save()
        return Response(custom_json(custom))

    def delete(self, request, role):
        """Delete a custom role. Anyone who has it (deactivated accounts too) moves to another role first: `move_to`."""
        custom = get_custom(role)
        if not custom:
            raise ValidationError('Built-in roles can’t be deleted.')
        people = list(custom.members.all())
        with transaction.atomic():
            if people:
                to = str(request.data.get('move_to') or '')
                target = get_custom(to) if to.startswith('custom') else None
                if target and target.pk == custom.pk:
                    raise ValidationError('Pick a different role.')
                if not target:
                    try:
                        base = Role(to)
                    except ValueError:
                        raise ValidationError('Choose where the people with this role move to.')
                    if base not in permcatalog.EDITABLE_ROLES:
                        raise ValidationError('Choose where the people with this role move to.')
                for p in people:
                    p.role, p.custom_role, p.team_lead = (target.base, target, False) if target else (base, None, False)
                    p.save(update_fields=['role', 'custom_role', 'team_lead', 'updated_at'])
                moved = target.label if target else base.label
            audit.record(request, 'role.delete', 'Deleted a role', custom.label + (f' · {len(people)} moved to {moved}' if people else ''), result='alert' if people else 'ok')
            custom.delete()
        return Response({'ok': True})


class RoleResetView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request, role):
        custom = get_custom(role)
        if custom:  # back to how Taxpolis ships the role it is based on
            custom.changes, custom.updated_by = {}, request.user
            custom.save()
            audit.record(request, 'role.reset', 'Reset a role to its defaults', custom.label)
            return Response(custom_json(custom))
        role, lead = resolve(role)
        _editable(role)
        with transaction.atomic():
            RolePermissions.objects.filter(role=permcatalog.lead_key(role) if lead else role).delete()
            audit.record(request, 'role.reset', 'Reset a role to its defaults', permcatalog.lead_label(role) if lead else role.label)
        return Response(role_json(role, lead))
