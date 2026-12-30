"""Who may see and do what with leads.

The prototype's defaults (reference/Taxpolis-CRM-v2_6.html: permDefaults,
leadCan, canSetStatus, leadPermText). This table is how Taxpolis ships each
role; the Owner's changes on the Roles & permissions screen are applied over
it by rules_of(), and every check below goes through that, on the server.

call, link, reshare and to_process are the buttons for calling (Phase H),
document links and sending to Process (Phase D); they are listed now so the
screens show them to the right people.
"""
from accounts.models import Role
from accounts.permcatalog import CHANNELS, EDITABLE_ROLES, LEAD_ACTIONS
from accounts.roleperms import effective

ALL, OWN, NONE = 'all', 'own', 'none'

# role -> (which leads it sees, set of actions it may take)
LEAD_RULES = {
    Role.OWNER: (ALL, {'add', 'assign', 'edit', 'edit_id', 'status', 'remark', 'notify', 'call', 'link', 'reshare',
                       'to_process', 'alt_edit'}),
    Role.CALLER: (OWN, {'status', 'remark', 'call', 'link', 'reshare', 'to_process', 'alt_edit'}),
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
           'message', 'alt_edit']
ROW_ACTIONS = ['status', 'call', 'link', 'to_process', 'message', 'remark']


def rules_of(profile):
    """(which leads, allowed actions) for this person: the shipped rules with the Owner's changes on top."""
    sc, actions = LEAD_RULES.get(profile.role, (NONE, set()))
    if profile.role not in EDITABLE_ROLES:
        return sc, actions
    now = effective(profile)
    controlled = set().union(*LEAD_ACTIONS.values())
    actions = {a for a in actions if a not in controlled}
    for key, acts in LEAD_ACTIONS.items():
        if now[key]:
            actions |= acts
    return now['lead.scope'], actions


def channels_of(profile):
    """The ways this person may message clients."""
    if profile.role not in EDITABLE_ROLES:
        return MESSAGE_CHANNELS.get(profile.role, [])
    now = effective(profile)
    return [name for key, name in CHANNELS.items() if now[key]]


def scope(profile):
    return rules_of(profile)[0]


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
    sc, actions = rules_of(profile)
    if action == 'view':
        return sc != NONE and (lead is None or sc == ALL or lead.owner_id == profile.id)
    if action == 'message':
        # Messaging clients (Phase G): roles with channels, never a do-not-call lead, and not a referred friend waiting for approval.
        allowed = profile.role == Role.OWNER or bool(channels_of(profile))
        return allowed and (lead is None or (lead.status != 'dnc' and (sc == ALL or lead.owner_id == profile.id)
                                             and (profile.role == Role.OWNER or not waiting_approval(lead))))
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
    if action in ('call', 'link', 'reshare', 'to_process') and waiting_approval(lead) and profile.role not in (Role.OWNER, Role.COMPLIANCE):
        return False
    return True


def waiting_approval(lead):
    """A referred friend added by staff or a client's invite that the Owner or Compliance hasn't approved yet: in the CRM, but not to be called."""
    ref = getattr(lead, 'referral', None)
    return bool(ref is not None and ref.approved_at is None)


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
    sc, actions = rules_of(profile)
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
    if channels_of(profile):
        parts.append('message clients by ' + _join(channels_of(profile)))
    if 'remark' in actions:
        parts.append('add remarks')
    if 'notify' in actions:
        parts.append('notify the assigned agent')
    if 'assign' in actions:
        parts.append('add and assign leads')
    return f'You can {_join(parts)}. Your Admin sets these permissions.' if parts else ''


def can_see_source(profile):
    """Where a lead came from matters to the people who add and assign leads. Everyone else sees Remarks instead."""
    return profile.role == Role.OWNER or can(profile, 'add') or can(profile, 'assign')
