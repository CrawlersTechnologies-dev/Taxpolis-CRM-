"""Who sees clients' full mobile numbers.

The Owner sets, for each team, whether they see the full number, only the last four digits, or nothing. The rule is applied
on the server in every place that sends a phone number out, so a hidden number never reaches the person's browser.
The signed-in person is noted once per request (see `set_viewer`); `shown(number)` then gives them the right version.
"""
import re
from contextvars import ContextVar

from .models import PhoneVisibility, Profile, Role

MODES = [('full', 'Full number'), ('last4', 'Last 4 digits only'), ('hidden', 'Hidden')]
# What each team sees until the Owner changes it.
DEFAULTS = {Role.CALLER: 'full', Role.PROCESS: 'last4', Role.CPA: 'last4', Role.BILLING: 'full', Role.SUPPORT: 'full', Role.COMPLIANCE: 'full', Role.HR: 'hidden'}
# Who may copy a number or email out of the CRM (select it, copy it, drag it) until the Owner allows a team. Nobody but the Owner by default.
COPY_DEFAULTS = {}
TEAMS = [(Role.CALLER, 'Agents'), (Role.PROCESS, 'Process team'), (Role.CPA, 'CPA team'), (Role.BILLING, 'Billing team'), (Role.SUPPORT, 'Support team'),
         (Role.COMPLIANCE, 'Compliance'), (Role.HR, 'HR')]

_mode = ContextVar('phone_mode', default='full')
_who = ContextVar('phone_viewer', default=None)  # the signed-in person, for rules that depend on who is looking


def modes():
    """The mode for every team: the Owner's choice, or the shipped default."""
    saved = dict(PhoneVisibility.objects.values_list('role', 'mode'))
    return {role: saved.get(role, DEFAULTS[role]) for role, _ in TEAMS}


def mode_for(profile):
    if profile is None or profile.role in (Role.OWNER, Role.CLIENT):
        return 'full'
    row = PhoneVisibility.objects.filter(role=profile.role).first()
    return row.mode if row else DEFAULTS.get(profile.role, 'full')


def copies():
    """Whether each team may copy numbers: the Owner's choice, or the shipped default."""
    saved = dict(PhoneVisibility.objects.exclude(copy_ok=None).values_list('role', 'copy_ok'))
    return {role: saved.get(role, COPY_DEFAULTS.get(role, False)) for role, _ in TEAMS}


def may_copy(profile):
    """May this person copy phone numbers out of the CRM? The Owner always; clients see only their own details."""
    if profile is None or profile.role in (Role.OWNER, Role.CLIENT):
        return True
    row = PhoneVisibility.objects.filter(role=profile.role).exclude(copy_ok=None).first()
    return row.copy_ok if row else COPY_DEFAULTS.get(profile.role, False)


def may_copy_email(profile):
    """May this person copy email addresses out of the CRM? Set apart from phone numbers on the Mobile numbers screen;
    until the Owner sets it, it follows the phone setting (as before)."""
    if profile is None or profile.role in (Role.OWNER, Role.CLIENT):
        return True
    row = PhoneVisibility.objects.filter(role=profile.role).first()
    if row and row.email_copy_ok is not None:
        return row.email_copy_ok
    return may_copy(profile)


def email_copies():
    rows = {r.role: r.email_copy_ok for r in PhoneVisibility.objects.all()}
    phone = copies()
    return {role: rows[role] if rows.get(role) is not None else phone[role] for role, _ in TEAMS}


def may_see_signup_answers(profile):
    """May this person see what a client answered in the step-by-step sign-up (marital status, visa, income...)?
    The Owner decides per team on the Mobile numbers screen; until then every team sees them. The Owner always does."""
    if profile is None or profile.role in (Role.OWNER, Role.CLIENT):
        return True
    row = PhoneVisibility.objects.filter(role=profile.role).only('signup_answers_ok').first()
    return True if not row or row.signup_answers_ok is None else row.signup_answers_ok


def signup_answers():
    rows = {r.role: r.signup_answers_ok for r in PhoneVisibility.objects.all()}
    return {role: rows.get(role) is not False for role, _ in TEAMS}


def set_viewer(profile):
    """Called when a request has signed the person in. One small query per request."""
    _mode.set(mode_for(profile))
    _who.set(profile)


def reset():
    _mode.set('full')
    _who.set(None)


def viewer():
    return _who.get()


def can_see_full():
    return _mode.get() == 'full'


def mask(number, mode):
    digits = re.sub(r'\D', '', str(number or ''))
    if not number or mode == 'full':
        return number
    return 'Hidden' if mode == 'hidden' else '••• ••• ' + digits[-4:]


def shown(number):
    """The number as the person making this request may see it."""
    return mask(number, _mode.get())
