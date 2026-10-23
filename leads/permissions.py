"""Who may see and do what with leads.

The prototype's defaults (reference/Taxpolis-CRM-v2_6.html: permDefaults,
leadCan, canSetStatus, leadPermText). The Roles & permissions screen will
make these editable later; until then this table is the rule, enforced on
the server.

call, link, reshare and to_process are the buttons for calling (Phase H),
document links and sending to Process (Phase D); they are listed now so the
screens show them to the right people.
"""
from accounts.models import Role

ALL, OWN, NONE = 'all', 'own', 'none'

# role -> (which leads it sees, set of actions it may take)
LEAD_RULES = {
    Role.OWNER: (ALL, {'add', 'assign', 'edit', 'edit_id', 'status', 'remark', 'notify', 'call', 'link', 'reshare',
                       'to_process'}),
    Role.CALLER: (OWN, {'status', 'remark', 'call', 'link', 'reshare', 'to_process'}),
    Role.SUPPORT: (ALL, {'status', 'remark', 'notify', 'call', 'reshare'}),
    Role.PROCESS: (ALL, {'remark', 'notify'}),
    Role.BILLING: (ALL, {'remark', 'notify'}),
    Role.COMPLIANCE: (ALL, set()),  # read-only
    Role.CPA: (NONE, set()),
    Role.HR: (NONE, set()),
    Role.CLIENT: (NONE, set()),
}

# Message channels each role may use with clients (Phase G), for the access note.
MESSAGE_CHANNELS = {
    Role.CALLER: ['email', 'WhatsApp', 'SMS'],
    Role.SUPPORT: ['email', 'WhatsApp', 'SMS'],
    Role.BILLING: ['email', 'WhatsApp', 'SMS'],
    Role.PROCESS: ['email'],
}

ACTIONS = ['add', 'assign', 'edit', 'edit_id', 'status', 'remark', 'notify', 'call', 'link', 'reshare', 'to_process',
           'message']
ROW_ACTIONS = ['status', 'call', 'link', 'to_process']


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
    if action == 'message':
        # Messaging clients (Phase G): roles with channels, never a do-not-call lead.
        allowed = profile.role == Role.OWNER or bool(MESSAGE_CHANNELS.get(profile.role))
        return allowed and (lead is None or (lead.status != 'dnc' and (sc == ALL or lead.owner_id == profile.id)))
    if action not in actions:
        return False
    if lead is None:
        return True
    if sc == OWN and lead.owner_id != profile.id:
        return False
    # Status: anyone but the owner may only change leads assigned to them,
    # and a lead that became a client is moved on by its case.
    if action == 'status':
        if lead.status == 'client':
            return False
        if profile.role != Role.OWNER and lead.owner_id != profile.id:
            return False
    # Calling and documents need an assigned lead that isn't on do-not-call.
    if action in ('call', 'link', 'reshare', 'to_process') and (lead.status == 'dnc' or not lead.owner_id):
        return False
    return True


def actions_for(profile, lead=None, names=ACTIONS):
    """Each action as true/false, so the screen shows only what's allowed."""
    return {name: can(profile, name, lead) for name in names}


def _join(items):
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


def access_text(profile):
    """The prototype's note above the Leads table, e.g. "You can view every lead, …"."""
    if profile.role == Role.OWNER:
        return ''
    if profile.role == Role.COMPLIANCE:
        return 'Read-only view of every lead.'
    sc, actions = LEAD_RULES.get(profile.role, (NONE, set()))
    parts = []
    if sc == ALL:
        parts.append('view every lead')
    elif sc == OWN:
        parts.append('view the leads assigned to you')
    if 'call' in actions:
        parts.append('call')
    if 'link' in actions:
        parts.append('generate document links')
    elif 'reshare' in actions:
        parts.append('re-send document links')
    if 'to_process' in actions:
        parts.append('send leads to Process')
    if MESSAGE_CHANNELS.get(profile.role):
        parts.append('message clients by ' + _join(MESSAGE_CHANNELS[profile.role]))
    if 'remark' in actions:
        parts.append('add remarks')
    if 'notify' in actions:
        parts.append('notify the assigned agent')
    if 'assign' in actions:
        parts.append('add and assign leads')
    return f'You can {_join(parts)}. Your Admin sets these permissions.' if parts else ''
