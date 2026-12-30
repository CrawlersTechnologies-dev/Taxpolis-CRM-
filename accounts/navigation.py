"""Which sidebar sections and screens each role may open, and their headings.

Read from the prototype (reference/Taxpolis-CRM-v2_6.html) by signing in to
it as each role and recording its sidebar, so the order, labels, titles and
descriptions match it exactly. Differences on purpose:
- The prototype's Marketing role is left out (not in CLAUDE.md's role list).
- Detail pages (one lead, case or ticket) are not sidebar screens.
These are how Taxpolis ships each role. The Owner's changes on the Roles & permissions
screen (permcatalog.py, roleperms.py) switch modules on or off over them.
"""
from .models import Role
from .permcatalog import EDITABLE_ROLES

# Sidebar sections: key -> (label, icon, [tab screens in tab order])
TEAMS = {
    'home': ('My work', 'home', []),
    'leads': ('Lead management', 'phone', ['leads', 'dialer', 'analytics', 'import', 'agrefs', 'lbag']),
    'cases': ('Cases', 'folder', ['cases', 'efiled']),
    'process': ('Document review', 'file', ['review', 'itk_process', 'lbproc']),
    'cpa': ('CPA desk', 'brief', ['cpaleads', 'cpadesk', 'itk_cpa', 'lbcpa']),
    'billing': ('Billing', 'receipt', ['billing', 'billdial', 'refpay', 'itk_billing', 'lbbil']),
    'support': ('Support', 'head', ['esign', 'tickets', 'inbox', 'kb', 'lbsup', 'irsdues']),
    'comms': ('Communication', 'msg', ['comms', 'templates']),
    'chat': ('Team chat', 'chat', ['chat']),
    'inhouse': ('In-house tickets', 'brief', ['inhouse']),
    'compliance': ('Compliance', 'shield', [
        'cmphome', 'cmpcomms', 'cmpleads', 'cmpsla', 'cmpact', 'cmplogins', 'cmpwarn',
        'callreview', 'archive', 'audit', 'incidents',
    ]),
    'hr': ('HR', 'user', [
        'hrhome', 'hremp', 'hrletters', 'hrpay', 'hradv', 'hrappr', 'hrbreak',
        'liveboard', 'leave', 'shifts', 'hrinc', 'myhr', 'hrme',
    ]),
    'admin': ('Admin', 'gear', [
        'users', 'signups', 'roles', 'doclinks', 'docfields', 'leadids', 'cpafirms', 'sheetimp',
        'qlinks', 'farchive', 'cpamove', 'caserules', 'clogins', 'pcontrol', 'phvis', 'wanum', 'refrules', 'feevis', 'ccvis', 'loginalerts', 'irsacc', 'reflds',
    ]),
    'owner': ('Owner', 'chart', ['owner', 'daily', 'teamrep', 'health', 'scorecards', 'allboard', 'cact']),
    'portal': ('Client portal', 'user', ['portal', 'pdetails', 'pprev', 'phelp', 'myrefs']),
}

# Support works tickets, not a lead list: its Leads section is Ticket leads, and its dialer the Ticket dialer.
ROLE_LABELS = {Role.SUPPORT: {'section:leads': 'Ticket leads', 'leads': 'Ticket leads', 'dialer': 'Ticket dialer'}}
ROLE_LEDES = {Role.SUPPORT: {
    'leads': 'Clients with open tickets. Call them, open the ticket, and resolve it. New tickets and urgent ones come first.',
    'dialer': 'Call clients with open tickets, one after another. Not-contacted and urgent tickets come first.'},
    Role.BILLING: {'leads': 'Clients whose estimate the CPA has prepared. Send the estimate, take payment and collect bank details.'},
    Role.PROCESS: {'leads': 'Leads that agents moved to Process. New leads stay with the agents until documents arrive.'}}

# Tab labels where they differ from the sidebar label.
TAB_LABELS = {
    'loginalerts': 'Login alerts',
    'cmphome': 'Overview', 'cmpcomms': 'Communications', 'cmplogins': 'Logins', 'cmpwarn': 'Warnings',
    'callreview': 'Call review', 'archive': 'Archive', 'liveboard': 'Live board', 'shifts': 'Shifts',
    'billing': 'Invoices & payments', 'myrefs': 'Referrals', 'sheetimp': 'Import from sheets',
    'kb': 'Knowledge base', 'owner': 'Dashboard', 'review': 'Review queue',
}

# screen -> (section, sidebar label, page title, description)
SCREENS = {
    'home': ('home', 'My work', 'My work', ''),
    'leads': ('leads', 'Leads', 'Leads', 'Add or upload leads, then assign them to agents. Duplicates are blocked by phone and email.'),
    'import': ('leads', 'Upload leads', 'Upload leads', 'Upload a CSV of leads. Duplicates are skipped, and you can assign the new leads to an agent in one step.'),
    'dialer': ('leads', 'Dialer', 'Dialer', 'Your call queue. Ring from your own phone, then log what happened in one step; it is saved on the lead and counted in Analytics.'),
    'agrefs': ('leads', 'Referrals', 'Referrals', 'Ask your clients to refer friends. Every friend who signs up with their link is tracked to the client and to you.'),
    'analytics': ('leads', 'Analytics', 'Analytics', 'Agent activity across calls, document links and leads handled.'),
    'cases': ('cases', 'Case tracker', 'Case tracker', 'Every case from document link to closure, with who it’s waiting on.'),
    'efiled': ('cases', 'Filed returns', 'Filed returns', 'Every filed return with its IRS status, refund status and whether the client was informed.'),
    'review': ('process', 'Document review', 'Document review', 'Cases the client has submitted. Approve and forward to a CPA, or return to the agent with remarks.'),
    'cpadesk': ('cpa', 'CPA desk', 'CPA desk', 'Quote approved cases, file paid cases, and close cases once the signature is verified.'),
    'cpaleads': ('cpa', 'My leads', 'My leads', 'Track every client from estimate to filing. Assign clients with pending dues or missing bank details to Support.'),
    'billing': ('billing', 'Invoices and payments', 'Invoices and payments', 'Send CPA estimates to clients, share payment links, collect bank details and confirm payments so the CPA can start filing.'),
    'billdial': ('billing', 'Auto dialer', 'Auto dialer', 'Call clients one after another: estimates to discuss, payments pending and missing bank details.'),
    'refpay': ('billing', 'Referral payouts', 'Referral payouts', 'Pay the cash rewards clients have earned for referring friends. The reward amounts and rules are set by the Owner in Admin → Referral rules.'),
    'esign': ('support', 'E-signatures', 'E-signatures', 'After the CPA finishes, contact the client to sign, then verify the signature so the CPA can close the case.'),
    'irsdues': ('support', 'IRS dues', 'IRS dues', 'Clients who asked us to help them pay what they owe the IRS or the state. Billing sends them here; help once the return is filed, then mark them cleared.'),
    'inhouse': ('inhouse', 'My tickets', 'My in-house tickets', 'In-house tickets only: what other teams asked you for, and what you asked other teams (Support, Billing, Process, CPA or an agent). Work them most urgent first and close them so the person who raised them knows.'),
    'tickets': ('support', 'Tickets', 'Tickets', 'Every request in one place: from clients (portal, WhatsApp, email, calls) and raised by agents, Billing, CPA and other teams.'),
    'inbox': ('support', 'WhatsApp inbox', 'WhatsApp inbox', 'Two-way WhatsApp on the client timeline. SSNs and account numbers are blocked automatically.'),
    'kb': ('support', 'Knowledge base and booking', 'Knowledge base and booking', 'Ready answers for client questions, and CPA call booking across US and India time zones.'),
    'templates': ('comms', 'Templates', 'Templates', 'Reusable messages for email, WhatsApp and SMS. Choose which teams can use each one.'),
    'comms': ('comms', 'Conversations', 'Conversations', 'Calls, emails, WhatsApp and SMS with every client, in one timeline.'),
    'chat': ('chat', 'Team chat', 'Team chat', 'Message your team one-to-one or in groups. Mention a case (TX-4101) or lead to link it.'),
    'cmphome': ('compliance', 'Compliance overview', 'Compliance overview', 'Risky messages, ignored leads, slow replies and unusual logins across every team, in one place.'),
    'cmpcomms': ('compliance', 'Communications monitor', 'Communications monitor', 'Every email, WhatsApp, SMS, call note, ticket, portal and team chat message sent from Taxpolis, scanned for risky language.'),
    'cmpleads': ('compliance', 'Lead watch', 'Lead watch', 'Leads that were ignored, missed or left without follow-up, by team member.'),
    'cmpsla': ('compliance', 'Response SLA', 'Response SLA', 'Client messages nobody has answered. WhatsApp and SMS within 1 hour; email, tickets and portal messages within 4 hours.'),
    'cmpact': ('compliance', 'Agent activity', 'Agent activity', 'What each team member did over the last 7 days: sign-ins, attendance, calls, messages, lead and case updates.'),
    'cmplogins': ('compliance', 'Sign-in monitor', 'Sign-in monitor', 'Every staff sign-in with its network address and device. Failed attempts, new devices or addresses and odd hours are flagged.'),
    'cmpwarn': ('compliance', 'Warnings and notices', 'Warnings and notices', 'Every notice and warning sent to the team, and whether they acknowledged it.'),
    'callreview': ('compliance', 'Call & email review', 'Call & email review', 'Every agent call and email is recorded, archived and scanned for risky language. Flagged items land here for review.'),
    'archive': ('compliance', 'Message archive', 'Message archive', 'Every email, WhatsApp, SMS, ticket and portal message, searchable. Read-only.'),
    'audit': ('compliance', 'Audit log', 'Audit log', 'Who viewed, edited, exported or signed what, and when. Tamper-proof: entries can never be edited or deleted by anyone, and Verify log proves nothing was removed.'),
    'incidents': ('compliance', 'Incidents', 'Incidents', 'Complaints, suspicious access and corrective actions, with owner and status.'),
    'hrhome': ('hr', 'Overview', 'HR overview', 'People, payroll, letters and attendance for the whole team.'),
    'hremp': ('hr', 'Employees', 'Employees', 'Everyone on the team, with salary, documents and letter status.'),
    'hrletters': ('hr', 'Letters', 'Letters', 'Offer, appointment, warning, appraisal and relieving letters. See who opened, signed or acknowledged each one.'),
    'hrpay': ('hr', 'Payroll', 'Payroll and payslips', 'Monthly salary with loss of pay, break penalties and advance recovery. Track which payslips were sent and opened.'),
    'hrinc': ('hr', 'Incentives', 'Incentives', 'Reward people for their results: set the rate per team, add incentives from their performance or by hand, approve them, and they are paid with that month’s salary.'),
    'hradv': ('hr', 'Advances', 'Salary advances', 'Advance requests, approvals and monthly recovery from salary.'),
    'hrappr': ('hr', 'Appraisals', 'Appraisals', 'Annual appraisal 2026 · rate each person, decide the increment and send the appraisal letter.'),
    'hrbreak': ('hr', 'Breaks', 'Break policy and penalties', 'Everyone gets a daily break. Extra minutes beyond it come from a monthly allowance. Crossing the allowance means loss of pay or a salary deduction.'),
    'myhr': ('hr', 'My HR', 'My HR', 'Your letters, payslips, salary advances and break allowance.'),
    'hrme': ('hr', 'My attendance', 'My attendance', ''),
    'leave': ('hr', 'Leave', 'Leave', 'Request leave, see balances, and approve team requests. March–April are peak season: one person per team per day.'),
    'liveboard': ('hr', 'Team live board', 'Team live board', 'Who is online, on break, late, absent or on leave right now.'),
    'shifts': ('hr', 'Shifts and location', 'Shifts and location', 'Night shifts for US-facing teams, day shifts for back office. Clock-in outside approved networks is blocked.'),
    'users': ('admin', 'Team accounts', 'Team accounts', 'Create staff accounts, give each one a role and control who can sign in.'),
    'roles': ('admin', 'Roles & permissions', 'Roles & permissions', 'Turn features on or off for each role. Changes apply immediately.'),
    'doclinks': ('admin', 'Document links', 'Document links', 'Every secure upload link sent to clients. Create, edit, turn off or delete links here.'),
    'docfields': ('admin', 'Document fields', 'Document fields', 'Choose what clients are asked for on the upload link: documents to upload and questions to answer.'),
    'leadids': ('admin', 'Lead IDs', 'Lead IDs', 'Every lead gets an ID from its source, e.g. Meta Ads → MT-1000, Referral → REF-261. Admin can add sources and change prefixes.'),
    'cpafirms': ('admin', 'CPA firms', 'CPA firms', 'Each CPA firm has its own file number series. A file takes its number from the firm of the CPA it is assigned to.'),
    'sheetimp': ('admin', 'Import from Google Sheets', 'Import from Google Sheets', 'Copy the rows from your sheet (with the header row) and paste them here. Past files go to the archive so old file numbers can be linked; open leads are created with their lead ID.'),
    'qlinks': ('admin', 'Quick links', 'Quick links', 'Tax tools and forms shown to clients in the portal (Tax tools) and to staff in the Knowledge base.'),
    'farchive': ('admin', 'Filed archive', 'Filed archive', 'Every closed file is saved here with its full record: client, filing, estimate, invoice, IRS status, documents and history. Download one or export all.'),
    'cpamove': ('admin', 'Reassign CPA files', 'Reassign CPA files', 'Move open files from one CPA to another, e.g. when someone is on leave or leaves the firm. Every move is logged on the file.'),
    'clogins': ('admin', 'Client logins', 'Client logins', 'Bring today’s clients in from a sheet (matched by file number, email and mobile), then email them their portal login.'),
    'caserules': ('admin', 'Case rules', 'Case rules', 'Choose how cases move. For now: whether a new client’s case has to wait for the completed questionnaire before Process, the CPA and Billing can act on it.'),
    'pcontrol': ('admin', 'Client portal', 'Client portal', 'Choose what clients see on their dashboard, which pages are in their sidebar, and post banner notices.'),
    'wanum': ('admin', 'WhatsApp numbers', 'WhatsApp numbers', 'Choose which team sends from which business WhatsApp number. Replies go to the team that owns the number.'),
    'phvis': ('admin', 'Mobile numbers', 'Mobile numbers', 'Choose which teams see clients’ full mobile numbers on cases, lists and the dialer. Hidden numbers can still be called from the CRM.'),
    'loginalerts': ('admin', 'Login alerts on WhatsApp', 'Login alerts on WhatsApp', 'Get told when a team member signs in from somewhere unusual, or for every sign-in. Choose what counts as suspicious and who gets the message.'),
    'signups': ('admin', 'New sign-ups', 'New sign-ups', 'Every client who created their own portal account: what they agreed to, who referred them, and who is working them. Assign them to agents.'),
    'feevis': ('admin', 'Fee visibility', 'Fee visibility', 'Choose which teams see what clients pay: this year’s fee and the fee from their previous year. Hidden fees disappear from the case tracker and case pages.'),
    'ccvis': ('admin', 'Closed cases', 'Closed cases', 'Choose who can still see a case after it is closed: whole teams, plus exceptions for single people. Hidden cases disappear from the case tracker, lists, search and case pages.'),
    'irsacc': ('admin', 'IRS status access', 'IRS status access', 'Choose which teams can update a filed return’s IRS status and refund status and send the client the update, which can only view it, and which don’t see it.'),
    'itk_billing': ('billing', 'Internal tickets', 'Internal tickets', 'Questions and requests raised for the billing team by other teams from a case or lead. Reply, resolve, and the person who raised it is notified.'),
    'itk_process': ('process', 'Internal tickets', 'Internal tickets', 'Questions and requests raised for the process team by other teams from a case or lead. Reply, resolve, and the person who raised it is notified.'),
    'itk_cpa': ('cpa', 'Internal tickets', 'Internal tickets', 'Questions and requests raised for the cpa team by other teams from a case or lead. Reply, resolve, and the person who raised it is notified.'),
    'reflds': ('admin', 'Referral leads', 'Referral leads', 'Friends that clients referred by phone, WhatsApp or email, added by Agents, Billing and Support. Assign them to agents now, or download the list.'),
    'refrules': ('admin', 'Referral rules', 'Referral rules', 'Choose how clients are rewarded: the fee refunded after the first paid referrals, then cash by friend type, and what a referred friend gets off. Clients see the offer and their progress in the portal.'),
    'owner': ('owner', 'Owner dashboard', 'Owner dashboard', 'Leads, cases, revenue and exceptions across every team, live.'),
    'cact': ('owner', 'Client activity', 'Client activity', 'What clients do: sign up, open the link, upload, sign, pay, check their refund. Agents and teams are told as it happens.'),
    'daily': ('owner', 'Daily report', 'Daily report', 'Sent every morning by WhatsApp and email, built from live numbers.'),
    'lbag': ('leads', 'Leaderboard', 'Agent leaderboard', 'How many leads each agent turned into cases (documents received), how many became paying clients, and the calls behind it. Calculated live.'),
    'lbbil': ('billing', 'Leaderboard', 'Billing leaderboard', 'Which agents closed the most clients and brought in the most fee revenue, and how the Billing team is doing. A closing is a client who paid the full invoice.'),
    'lbproc': ('process', 'Leaderboard', 'Process leaderboard', 'How many files each person in Process reviewed, approved or returned.'),
    'lbcpa': ('cpa', 'Leaderboard', 'CPA leaderboard', 'Estimates prepared, returns filed and cases closed by each CPA, with the fee revenue from their paid files.'),
    'lbsup': ('support', 'Team performance', 'Team performance', 'How many tickets each person in Support resolved, how fast they answered and what clients rated them. Calculated live.'),
    'teamrep': ('owner', 'Team report', 'Team report', 'What every team did, person by person, for the day or the period. Season totals to date are at the top.'),
    'health': ('owner', 'Employee health', 'Employee health', 'One score per person for the last 30 days: attendance (40%), output against their team (40%) and overdue work (20%).'),
    'scorecards': ('owner', 'Scorecards', 'Scorecards', 'Output per person across the workflow, calculated live.'),
    'allboard': ('owner', 'Leaderboards', 'Leaderboards', 'The top performers in every team for the period. Open a team to see the full ranking.'),
    'portal': ('portal', 'My case', 'My case', ''),
    'pdetails': ('portal', 'My details', 'My details', 'Your tax notes sheet. Keep it up to date; your Taxpolis team sees every change.'),
    'pprev': ('portal', 'Previous years', 'Previous years', 'Your past tax returns filed with Taxpolis and the documents you sent us each year.'),
    'phelp': ('portal', 'Help & requests', 'Help & requests', 'Raise a ticket with our support team and see every reply here.'),
    'myrefs': ('portal', 'Referrals & earnings', 'Referrals', ''),
    'ptools': ('portal', 'Tax tools', 'Tax tools', 'Official IRS tools and forms in one place. Links open on irs.gov.'),
}

# Descriptions that change with the role (the prototype words them per team).
LEDE_BY_ROLE = {
    'leads': {
        Role.CALLER: 'Leads assigned to you. Call, update the status, and share the document link when they’re interested.',
        Role.PROCESS: 'Leads that agents moved to Process. New leads stay with the agents until documents arrive.',
        Role.BILLING: 'Clients whose estimate the CPA has prepared. Send the estimate, take payment and collect bank details.',
        Role.SUPPORT: 'Clients who raised a ticket or were assigned to you, and clients with dues. Contact them, then mark the ticket resolved so the client sees it.',
        Role.COMPLIANCE: 'Every lead and where it stands. Use remarks and notifications to coordinate with the assigned agent.',
    },
    'dialer': {
        Role.SUPPORT: 'Call clients with open tickets, one after another. Not-contacted and urgent tickets come first.',
    },
    'analytics': {
        Role.CALLER: 'Your calls, links shared and leads handled. Use it to plan your day.',
    },
    'cases': {
        Role.CALLER: 'Your clients’ cases. Track document uploads and act when a case comes back to you.',
    },
    'templates': {
        Role.CALLER: 'Templates your team can use. Open a lead and press Message to send one.',
        Role.PROCESS: 'Templates your team can use. Open a lead and press Message to send one.',
        Role.BILLING: 'Templates your team can use. Open a lead and press Message to send one.',
        Role.SUPPORT: 'Templates your team can use. Open a lead and press Message to send one.',
        Role.COMPLIANCE: 'Every message template and who can use it. Read-only.',
    },
    'comms': {
        Role.CALLER: 'Calls, emails, WhatsApp and SMS with your leads, in one timeline.',
        Role.BILLING: 'Message clients at the invoice and payment stage. Every message is saved on the lead.',
    },
}

MY_HR = ['myhr', 'hrme', 'leave']

# Each role's sidebar, in the prototype's order: [(section, [screens])].
ROLE_NAV = {
    Role.OWNER: [
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'import', 'dialer', 'agrefs', 'analytics', 'lbag']),
        ('cases', ['cases', 'efiled']),
        ('process', ['review', 'itk_process', 'lbproc']),
        ('cpa', ['cpadesk', 'cpaleads', 'itk_cpa', 'lbcpa']),
        ('billing', ['billing', 'billdial', 'refpay', 'itk_billing', 'lbbil']),
        ('support', ['esign', 'tickets', 'inbox', 'kb', 'lbsup', 'irsdues']),
        ('comms', ['templates', 'comms']),
        ('chat', ['chat']),
        ('compliance', TEAMS['compliance'][2][:7] + ['callreview', 'archive', 'audit', 'incidents']),
        ('hr', ['hrhome', 'hremp', 'hrletters', 'hrpay', 'hradv', 'hrappr', 'hrbreak',
                'myhr', 'hrme', 'leave', 'liveboard', 'shifts', 'hrinc']),
        ('admin', TEAMS['admin'][2]),
        ('owner', ['owner', 'daily', 'scorecards', 'allboard', 'cact', 'teamrep', 'health']),
    ],
    Role.CALLER: [
        ('home', ['home']),
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'dialer', 'agrefs', 'analytics', 'lbag']),
        ('cases', ['cases', 'efiled']),
        ('comms', ['templates', 'comms']),
        ('chat', ['chat']),
        ('hr', MY_HR),
    ],
    Role.PROCESS: [
        ('home', ['home']),
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'agrefs']),
        ('cases', ['cases', 'efiled']),
        ('process', ['review', 'itk_process', 'lbproc']),
        ('comms', ['templates', 'comms']),
        ('chat', ['chat']),
        ('hr', MY_HR),
    ],
    Role.CPA: [
        ('home', ['home']),
        ('cpa', ['cpadesk', 'cpaleads', 'itk_cpa', 'lbcpa']),  # right below My work: the CPA's main desk (the client's request)
        ('inhouse', ['inhouse']),
        ('cases', ['cases', 'efiled']),
        ('hr', MY_HR),
    ],
    Role.BILLING: [
        ('home', ['home']),
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'agrefs']),
        ('cases', ['cases', 'efiled']),
        ('billing', ['billing', 'billdial', 'refpay', 'itk_billing', 'lbbil']),
        ('comms', ['templates', 'comms']),
        ('chat', ['chat']),
        ('hr', MY_HR),
    ],
    Role.SUPPORT: [
        ('home', ['home']),
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'dialer', 'agrefs']),
        ('cases', ['cases', 'efiled']),
        ('support', ['esign', 'tickets', 'inbox', 'kb', 'lbsup', 'irsdues']),
        ('comms', ['templates', 'comms']),
        ('chat', ['chat']),
        ('hr', MY_HR),
    ],
    # Read-only view; its own section comes first.
    Role.COMPLIANCE: [
        ('compliance', TEAMS['compliance'][2]),
        ('inhouse', ['inhouse']),
        ('leads', ['leads', 'agrefs', 'lbag']),
        ('cases', ['cases', 'efiled']),
        ('comms', ['templates']),
        ('hr', MY_HR),
    ],
    Role.HR: [
        ('home', ['home']),
        ('inhouse', ['inhouse']),
        ('hr', ['hrhome', 'hremp', 'hrletters', 'hrpay', 'hradv', 'hrappr', 'hrbreak',
                'myhr', 'hrme', 'leave', 'liveboard', 'shifts', 'hrinc']),
    ],
    Role.CLIENT: [
        ('portal', ['portal', 'pdetails', 'pprev', 'phelp', 'myrefs', 'ptools']),
    ],
}

# The screen each role lands on after sign-in.
HOME_SCREEN = {
    Role.OWNER: 'owner', Role.CALLER: 'home', Role.PROCESS: 'review', Role.CPA: 'cpadesk',
    Role.BILLING: 'billing', Role.SUPPORT: 'esign', Role.COMPLIANCE: 'cmphome',
    Role.HR: 'hrhome', Role.CLIENT: 'portal',
}

ROLE_SCREENS = {role: {s for _, screens in nav for s in screens} for role, nav in ROLE_NAV.items()}
READ_ONLY_ROLES = {Role.COMPLIANCE}


def nav_for(profile):
    """This person's sidebar: the shipped one for their role, changed only where the Owner
    switched a module on or off on the Roles & permissions screen."""
    from .permcatalog import MODULES, defaults
    from .roleperms import effective

    base = ROLE_NAV.get(profile.role, [])
    if profile.role == Role.CLIENT:
        from portal.control import client_nav
        return client_nav(base)  # without the pages the Owner turned off
    if profile.role == Role.OWNER or profile.role not in EDITABLE_ROLES:
        return base
    now, shipped = effective(profile), defaults(profile.role)
    off, added = set(), []
    for module, module_screens in MODULES.items():
        key = f'mod.{module}'
        if shipped[key] and not now[key]:
            off.update(module_screens)
        elif now[key] and not shipped[key]:
            added.append(module)
    nav = [(team, [s for s in screens if s not in off]) for team, screens in base]
    for module in added:
        for screen in MODULES[module]:
            team = SCREENS[screen][0]
            section = next((entry for entry in nav if entry[0] == team), None)
            if section is None:
                section = (team, [])
                nav.append(section)
            if screen not in section[1]:
                section[1].append(screen)
    return [(team, screens) for team, screens in nav if screens]


def screens_for(profile):
    return {s for _, screens in nav_for(profile) for s in screens}


def can_open(profile, screen):
    return screen in screens_for(profile)


def home_screen(profile):
    """Where they land after sign-in: their usual home, or the first screen they can still open."""
    home = HOME_SCREEN[profile.role]
    if can_open(profile, home):
        return home
    nav = nav_for(profile)
    return nav[0][1][0] if nav else 'home'


def sidebar_for(profile):
    """Sections this person sees, in order, each with only its screens."""
    return [
        {
            'key': team,
            'label': ROLE_LABELS.get(profile.role, {}).get('section:' + team, TEAMS[team][0]),
            'icon': TEAMS[team][1],
            'items': [{'key': s, 'label': ROLE_LABELS.get(profile.role, {}).get(s, SCREENS[s][1])} for s in screens],
        }
        for team, screens in nav_for(profile)
    ]


def screen_info(profile, screen):
    """Heading, description and tabs for one screen, as this person sees it."""
    role = profile.role
    team, _, title, lede = SCREENS[screen]
    allowed = screens_for(profile)
    tabs = [
        {'key': s, 'label': ROLE_LABELS.get(role, {}).get(s) or TAB_LABELS.get(s, SCREENS[s][1])}
        for s in TEAMS[team][2] if s in allowed
    ]
    return {
        'screen': screen,
        'section': team,
        'eyebrow': ROLE_LABELS.get(role, {}).get('section:' + team, TEAMS[team][0]),
        'title': ROLE_LABELS.get(role, {}).get(screen, title),
        'label': ROLE_LABELS.get(role, {}).get(screen, title),
        'lede': ROLE_LEDES.get(role, {}).get(screen) or LEDE_BY_ROLE.get(screen, {}).get(role, lede),
        # The prototype shows tabs only when there is more than one to choose.
        'tabs': tabs if len(tabs) > 1 and team != 'portal' else [],
        'read_only': role in READ_ONLY_ROLES and team != 'compliance',
    }
