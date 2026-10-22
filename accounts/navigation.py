"""Which sidebar sections and screens each role may open.

Built from the prototype's defaults (reference/Taxpolis-CRM-v2_6.html: TEAMS,
ROLES, permDefaults and allowed()). Differences on purpose:
- Staff do not see the Client portal section; it is for clients only.
- Detail pages (a single lead, case or ticket) are not sidebar screens.
Per-role permission editing (Roles & permissions screen) comes later; until
then these defaults are the rules, and the server enforces them.
"""
from .models import Role

# Sections in sidebar order: (key, label, [(screen key, screen label), ...])
SECTIONS = [
    ('home', 'My work', [('home', 'My work')]),
    ('leads', 'Lead management', [
        ('leads', 'Leads'), ('dialer', 'Dialer'), ('analytics', 'Analytics'), ('import', 'Upload leads'),
    ]),
    ('cases', 'Cases', [('cases', 'Case tracker')]),
    ('process', 'Document review', [('review', 'Review queue')]),
    ('cpa', 'CPA desk', [('cpadesk', 'CPA desk')]),
    ('billing', 'Billing', [('billing', 'Invoices & payments'), ('refpay', 'Referral payouts')]),
    ('support', 'Support', [
        ('esign', 'E-signatures'), ('tickets', 'Tickets'), ('inbox', 'WhatsApp inbox'), ('kb', 'Knowledge base'),
    ]),
    ('comms', 'Communication', [('comms', 'Conversations'), ('templates', 'Templates')]),
    ('chat', 'Team chat', [('chat', 'Team chat')]),
    ('compliance', 'Compliance', [
        ('callreview', 'Call & email review'), ('archive', 'Archive'), ('audit', 'Audit log'), ('incidents', 'Incidents'),
    ]),
    ('hr', 'HR & Attendance', [
        ('hrme', 'My attendance'), ('leave', 'Leave'), ('liveboard', 'Live board'), ('shifts', 'Shifts'),
    ]),
    ('admin', 'Admin', [('users', 'Team accounts'), ('roles', 'Roles & permissions'), ('doclinks', 'Document links')]),
    ('owner', 'Owner', [('owner', 'Dashboard'), ('daily', 'Daily report'), ('scorecards', 'Scorecards')]),
    ('portal', 'Client portal', [('portal', 'My case'), ('myrefs', 'Referrals')]),
]

ALL_SCREENS = {screen for _, _, screens in SECTIONS for screen, _ in screens}
MY_ATTENDANCE = {'hrme', 'leave'}
COMMS = {'comms', 'templates'}

ROLE_SCREENS = {
    Role.OWNER: ALL_SCREENS - {'home', 'portal', 'myrefs'},
    Role.CALLER: {'home', 'leads', 'dialer', 'analytics', 'cases', 'chat'} | COMMS | MY_ATTENDANCE,
    Role.PROCESS: {'home', 'leads', 'cases', 'review', 'chat'} | COMMS | MY_ATTENDANCE,
    Role.CPA: {'home', 'cases', 'cpadesk'},
    Role.BILLING: {'home', 'leads', 'cases', 'billing', 'refpay', 'chat'} | COMMS | MY_ATTENDANCE,
    Role.SUPPORT: {'home', 'leads', 'dialer', 'cases', 'esign', 'tickets', 'inbox', 'kb', 'chat'}
    | COMMS | MY_ATTENDANCE,
    # Read-only view of everything except team chat and account admin.
    Role.COMPLIANCE: ALL_SCREENS - {'chat', 'users', 'roles', 'portal', 'myrefs'},
    Role.HR: {'home', 'hrme', 'leave', 'liveboard', 'shifts'},
    Role.CLIENT: {'portal', 'myrefs'},
}

# The screen each role lands on after sign-in.
HOME_SCREEN = {
    Role.OWNER: 'owner', Role.CALLER: 'home', Role.PROCESS: 'review', Role.CPA: 'cpadesk',
    Role.BILLING: 'billing', Role.SUPPORT: 'esign', Role.COMPLIANCE: 'callreview',
    Role.HR: 'liveboard', Role.CLIENT: 'portal',
}

SCREEN_LABELS = {screen: label for _, _, screens in SECTIONS for screen, label in screens}


def can_open(role, screen):
    return screen in ROLE_SCREENS.get(role, set())


def sidebar_for(role):
    """Sections this role sees, each with only the screens it may open."""
    allowed = ROLE_SCREENS.get(role, set())
    sidebar = []
    for key, label, screens in SECTIONS:
        items = [{'key': s, 'label': l} for s, l in screens if s in allowed]
        if items:
            sidebar.append({'key': key, 'label': label, 'items': items})
    return sidebar
