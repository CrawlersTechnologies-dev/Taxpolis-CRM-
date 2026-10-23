"""Who may see and do what with leads.

The prototype's defaults (reference/Taxpolis-CRM-v2_6.html: permDefaults,
leadCan, canSetStatus). The Roles & permissions screen will make these
editable later; until then this table is the rule, enforced on the server.
"""
from accounts.models import Role

ALL, OWN, NONE = 'all', 'own', 'none'

# role -> (which leads it sees, set of actions it may take)
LEAD_RULES = {
    Role.OWNER: (ALL, {'add', 'assign', 'edit', 'status', 'remark', 'notify'}),
    Role.CALLER: (OWN, {'status', 'remark'}),
    Role.SUPPORT: (ALL, {'status', 'remark', 'notify'}),
    Role.PROCESS: (ALL, {'remark', 'notify'}),
    Role.BILLING: (ALL, {'remark', 'notify'}),
    Role.COMPLIANCE: (ALL, set()),  # read-only
    Role.CPA: (NONE, set()),
    Role.HR: (NONE, set()),
    Role.CLIENT: (NONE, set()),
}


def scope(profile):
    return LEAD_RULES.get(profile.role, (NONE, set()))[0]


def visible_leads(profile, queryset):
    """Only the leads this person may see."""
    sc = scope(profile)
    if sc == ALL:
        return queryset
    if sc == OWN:
        return queryset.filter(owner=profile)
    return queryset.none()


def can(profile, action, lead=None):
    """May this person take this action (on this lead, if given)?"""
    sc, actions = LEAD_RULES.get(profile.role, (NONE, set()))
    if action == 'view':
        return sc != NONE and (lead is None or sc == ALL or lead.owner_id == profile.id)
    if action not in actions:
        return False
    if lead is None:
        return True
    if sc == OWN and lead.owner_id != profile.id:
        return False
    # Status: anyone but the owner may only change leads assigned to them.
    if action == 'status' and profile.role != Role.OWNER and lead.owner_id != profile.id:
        return False
    return True


def actions_for(profile, lead=None):
    """Every action as true/false, so the screen can show only what's allowed."""
    names = ['add', 'assign', 'edit', 'status', 'remark', 'notify']
    return {name: can(profile, name, lead) for name in names}
