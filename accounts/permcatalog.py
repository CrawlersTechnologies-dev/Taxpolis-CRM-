"""Every permission the Roles & permissions screen can switch, and how Taxpolis ships it.

The list and the wording come from the prototype (PERM_CAT in the front end's demo/admin.js).
Defaults are worked out from the rules the server already used before the screen was real
(leads/permissions.py, navigation.py), so nothing changes until the Owner changes it.

`enforced` says whether the server already checks that switch. The others are stored and
shown, and start to apply when the feature they control is built.
"""
from .models import Role

# Roles whose permissions the Owner can edit. The Owner always has everything; clients are not staff.
EDITABLE_ROLES = [Role.CALLER, Role.SUPPORT, Role.PROCESS, Role.BILLING, Role.CPA, Role.COMPLIANCE, Role.HR]

# A team lead is an Agent, Support or Billing person with extra access. They keep everything their team has and get these on top.
# The Owner edits a team lead's access under its own role ("Agent team lead"...) on the Roles & permissions screen.
TEAM_LEADS = {
    Role.CALLER: ('Agent team lead', {'lead.scope': 'all', 'lead.assign': True, 'lead.edit': True, 'lead.reshare': True, 'lead.notify': True, 'mod.analytics': True,
                                      'comm.scope': 'all', 'chat.groups': True, 'lead.refAdd': True}),
    Role.SUPPORT: ('Support team lead', {'lead.scope': 'all', 'lead.assign': True, 'lead.edit': True, 'comm.scope': 'all', 'chat.groups': True, 'tpl.manage': True,
                                         'lead.refAdd': True}),
    Role.BILLING: ('Billing team lead', {'lead.scope': 'all', 'lead.assign': True, 'lead.edit': True, 'comm.scope': 'all', 'chat.groups': True, 'tpl.manage': True,
                                         'lead.refAdd': True}),
}


def lead_key(role):
    """The key a team lead role is stored and shown under, like 'caller_lead'."""
    return f'{role}_lead'


def lead_label(role):
    return TEAM_LEADS[role][0]


ROLE_DESCRIPTIONS = {
    Role.OWNER: 'Runs the business. Always has every permission.',
    Role.CALLER: 'Calls leads and shares document links.',
    Role.SUPPORT: 'Tickets, e-signatures and client questions.',
    Role.PROCESS: 'Checks documents before the CPA starts.',
    Role.BILLING: 'Invoices, payments and referral payouts.',
    Role.CPA: 'Quotes and files returns.',
    Role.COMPLIANCE: 'Watches calls, messages and sign-ins.',
    Role.HR: 'People, payroll, letters and attendance.',
}

# Module switch -> the screens it opens (key `mod.<name>`).
_COMPLIANCE = ['cmphome', 'cmpcomms', 'cmpleads', 'cmpsla', 'cmpact', 'cmplogins', 'cmpwarn',
               'callreview', 'archive', 'audit', 'incidents']
_MY_HR = ['myhr', 'hrme', 'leave']
MODULES = {
    'leads': ['leads', 'agrefs', 'lbag'], 'dialer': ['dialer'], 'analytics': ['analytics'], 'import': ['import'],
    'cases': ['cases', 'efiled'], 'process': ['review', 'itk_process', 'lbproc'], 'cpa': ['cpadesk', 'cpaleads', 'itk_cpa', 'lbcpa'],
    'billing': ['billing', 'billdial', 'refpay', 'itk_billing', 'lbbil'], 'support': ['esign', 'tickets', 'inbox', 'kb', 'lbsup', 'irsdues'],
    'comms': ['templates', 'comms'], 'chat': ['chat'], 'compliance': _COMPLIANCE, 'hr': _MY_HR,
    'hrmgr': ['hrhome', 'hremp', 'hrletters', 'hrpay', 'hrinc', 'hradv', 'hrappr', 'hrbreak', 'liveboard', 'shifts'],
    'owner': ['owner', 'daily', 'teamrep', 'health', 'scorecards', 'allboard', 'cact'],
}

# Lead switch -> the lead actions it allows (leads/permissions.py).
LEAD_ACTIONS = {
    'lead.call': {'call'}, 'lead.link': {'link'}, 'lead.reshare': {'reshare'}, 'lead.toProcess': {'to_process'},
    'lead.remark': {'remark'}, 'lead.notify': {'notify'}, 'lead.assign': {'add', 'assign'},
    'lead.edit': {'edit', 'edit_id'}, 'lead.altEdit': {'alt_edit'},
}
CHANNELS = {'comm.email': 'email', 'comm.whatsapp': 'WhatsApp', 'comm.sms': 'SMS'}

_SCOPE = [['none', 'None'], ['own', 'Assigned to them'], ['all', 'All leads']]
_COMM_SCOPE = [['none', 'None'], ['own', 'Their own leads'], ['billing', 'Clients at invoice stage'], ['all', 'All clients']]

# (key, label, help, options, enforced) inside (group, help) headings, in the prototype's order.
CATALOG = [
    ('Modules', 'Which sections appear in the sidebar', [
        ('mod.leads', 'Lead management', 'Leads list and lead pages', None, True),
        ('mod.dialer', 'Dialer', 'Browser calling', None, True),
        ('mod.analytics', 'Analytics', 'Calls, links and leads handled', None, True),
        ('mod.import', 'Upload leads', 'CSV import', None, True),
        ('mod.cases', 'Cases', 'Case tracker and case pages', None, True),
        ('mod.process', 'Document review', 'Process queue', None, True),
        ('mod.cpa', 'CPA desk', 'Quotes and returns', None, True),
        ('mod.billing', 'Billing', 'Invoices, payments and referral payouts', None, True),
        ('mod.support', 'Support', 'E-signatures, tickets, WhatsApp inbox, knowledge base', None, True),
        ('mod.comms', 'Communication', 'Client conversations and templates', None, True),
        ('mod.chat', 'Team chat', 'Internal chat', None, True),
        ('mod.compliance', 'Compliance', 'Call review, archive, audit log', None, True),
        ('mod.hr', 'My attendance & leave', 'Own attendance and leave requests', None, True),
        ('mod.hrmgr', 'HR manager views', 'Live board and shifts', None, True),
        ('mod.owner', 'Owner dashboard', 'Revenue, daily report, scorecards', None, True),
    ]),
    ('Leads', 'What this role can do with leads', [
        ('lead.scope', 'Which leads', '', _SCOPE, True),
        ('lead.call', 'Call leads', '', None, True),
        ('lead.link', 'Generate document links', '', None, True),
        ('lead.reshare', 'Re-send existing document links', '', None, True),
        ('lead.toProcess', 'Send leads to Process', '', None, True),
        ('lead.remark', 'Add remarks', '', None, True),
        ('lead.notify', 'Notify the assigned agent', '', None, True),
        ('lead.assign', 'Add, upload and assign leads', '', None, True),
        ('lead.edit', 'Edit lead details', '', None, True),
        ('lead.refAdd', 'Add referred friends', 'From Referrals: a friend’s details a client gave by phone, WhatsApp or email', None, False),
        ('lead.altEdit', 'Add / update alternate mobile and email', 'On the lead and case page, for clients who give another number or email', None, False),
    ]),
    ('Client communication', 'Messaging clients from the CRM', [
        ('comm.scope', 'Which clients', '', _COMM_SCOPE, False),
        ('comm.email', 'Email', '', None, True),
        ('comm.whatsapp', 'WhatsApp', '', None, True),
        ('comm.sms', 'SMS', '', None, True),
    ]),
    ('Templates', '', [
        ('tpl.use', 'Use templates', '', None, True),
        ('tpl.manage', 'Create, edit and delete templates', '', None, True),
    ]),
    ('Document links', '', [
        ('dl.view', 'View all document links', '', None, False),
        ('dl.create', 'Create links', '', None, False),
        ('dl.edit', 'Edit links', '', None, False),
        ('dl.delete', 'Delete links', '', None, False),
    ]),
    ('Billing', '', [
        ('bill.money', 'See revenue totals', 'The Collected this month, Outstanding and Discounts given cards at the top of Invoices and payments. Payments to confirm always shows.', None, True),
    ]),
    ('Team chat', '', [('chat.groups', 'Create group chats', '', None, True)]),
    ('Sensitive data', '', [
        ('data.ssn', 'See full SSN and bank details', 'Reveals the full number on screen (with a reason, saved in the audit log). Without it the person sees only the last 4 digits, so they can still confirm details with the client.', None, True),
        ('data.ssnEdit', 'Add or change SSN and bank details', 'Enter, replace or remove the SSN and bank account on a client. Separate from seeing them.', None, True),
        ('data.cdfxl', 'Download the tax notes sheet (Excel)', 'The Excel button on a client’s tax notes sheet. Anyone can still view the sheet on screen.', None, False),
    ]),
    ('Case hand-backs', 'Sending a file back to the previous team', [
        ('case.cpaBack', 'CPA: send a file back to Process', 'With remarks, e.g. a document is missing, wrong or for the wrong year', None, False),
        ('case.cpaChange', 'Change a file’s CPA', 'Hand an open file to another CPA from the case page (both CPAs are told and it is logged). The Owner can always do this.', None, False),
    ]),
]

KEYS = {item[0]: item for _, _, items in CATALOG for item in items}


def options_of(key):
    opts = KEYS[key][3]
    return [o[0] for o in opts] if opts else None


def catalog_json():
    return [{
        'group': group, 'help': help_,
        'items': [{'key': k, 'label': label, 'help': h, 'options': opts, 'enforced': enforced}
                  for k, label, h, opts, enforced in items],
    } for group, help_, items in CATALOG]


def defaults(role):
    """How Taxpolis ships this role: the same as the rules the server used before the screen was editable."""
    # Imported here: these modules import the permission lookup, which imports this one.
    from leads.permissions import LEAD_RULES, MESSAGE_CHANNELS, NONE

    from .navigation import ROLE_SCREENS

    screens = ROLE_SCREENS.get(role, set())
    p = {f'mod.{m}': any(s in screens for s in module_screens) for m, module_screens in MODULES.items()}
    scope, actions = LEAD_RULES.get(role, (NONE, set()))
    p['lead.scope'] = scope
    for key, acts in LEAD_ACTIONS.items():
        p[key] = acts <= actions
    channels = MESSAGE_CHANNELS.get(role, [])
    for key, name in CHANNELS.items():
        p[key] = name in channels
    p['comm.scope'] = {'caller': 'own', 'support': 'all', 'billing': 'billing', 'process': 'all'}.get(role, 'none')
    p['tpl.use'] = role in ('caller', 'support', 'process', 'billing')
    p['tpl.manage'] = False
    p['dl.view'] = role == Role.COMPLIANCE
    p['dl.create'] = p['dl.edit'] = p['dl.delete'] = False
    p['chat.groups'] = role in ('support', 'process', 'billing')
    p['data.ssn'] = role in (Role.OWNER, Role.PROCESS, Role.CPA)
    p['data.ssnEdit'] = role in (Role.OWNER, Role.PROCESS, Role.CPA, Role.BILLING)  # Billing may enter them (the client agreed); seeing them in full stays off
    p['lead.refAdd'] = role in (Role.CALLER, Role.BILLING, Role.SUPPORT)
    p['lead.altEdit'] = role == Role.CALLER
    p['data.cdfxl'] = role in (Role.PROCESS, Role.CPA)
    p['case.cpaBack'] = role == Role.CPA
    p['case.cpaChange'] = False  # only the Owner until the Owner switches it on for a role
    p['bill.money'] = False  # revenue totals: the Owner only, until switched on for a role (client, 2 Jan 2027)
    return p


def everything():
    """The Owner: every switch on, every list set to its widest choice."""
    return {k: ('all' if item[3] else True) for k, item in KEYS.items()}
