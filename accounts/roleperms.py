"""Look up what a person's role may do. The one place that reads the Roles & permissions table.

Every check on the server goes through here, so the role always comes from the Profile table
and the Owner's changes apply on the next request.
"""
from . import permcatalog
from .models import Role, RolePermissions


def effective(profile):
    """All switches for this person's role: shipped defaults with the Owner's changes on top.

    Looked up once per request (kept on the profile object, which lives for one request).
    """
    cached = getattr(profile, '_effective_permissions', None)
    if cached is not None:
        return cached
    role = profile.role
    if role == Role.OWNER:
        result = permcatalog.everything()
    elif getattr(profile, 'custom_role_id', None) and role in permcatalog.EDITABLE_ROLES:
        # A custom role: the base role as shipped, with the custom role's own switches on top (not the base role's changes).
        custom = profile.custom_role
        result = permcatalog.defaults(role)
        result.update({k: v for k, v in (custom.changes or {}).items() if valid(k, v)})
    else:
        result = permcatalog.defaults(role)
        if role in permcatalog.EDITABLE_ROLES:
            row = RolePermissions.objects.filter(role=role).first()
            if row:
                result.update({k: v for k, v in row.changes.items() if valid(k, v)})
            if profile.team_lead and role in permcatalog.TEAM_LEADS:
                result.update(permcatalog.TEAM_LEADS[role][1])  # the team lead extras...
                lead_row = RolePermissions.objects.filter(role=permcatalog.lead_key(role)).first()
                if lead_row:  # ...then whatever the Owner changed for the team lead role
                    result.update({k: v for k, v in lead_row.changes.items() if valid(k, v)})
    profile._effective_permissions = result
    return result


def valid(key, value):
    """Is this a switch we know, with a value it accepts? Anything else stored is ignored."""
    if key not in permcatalog.KEYS:
        return False
    options = permcatalog.options_of(key)
    return value in options if options else isinstance(value, bool)


def has(profile, key):
    """Is a yes/no switch on for this person?"""
    return bool(effective(profile).get(key))
