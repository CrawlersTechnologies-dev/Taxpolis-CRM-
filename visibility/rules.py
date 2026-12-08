"""Who sees what (Owner decides): clients' fees, closed cases, and the IRS status panel. Settings are stored as small JSON rows;
a team with no saved value behaves like the shipped default. The server applies these rules, so a hidden item is never sent."""
import threading
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from accounts.models import Profile, Role

from .models import Rule

TEAMS = [Role.CALLER, Role.PROCESS, Role.CPA, Role.BILLING, Role.SUPPORT, Role.COMPLIANCE, Role.HR]
TEAM_KEYS = [t.value for t in TEAMS]

# ---- fees: this year's fee ("cur") and last year's fee ("prev"), per team
FEE_DEFAULT = {'caller': (0, 0), 'process': (0, 0), 'cpa': (1, 1), 'billing': (1, 1), 'support': (1, 0), 'compliance': (1, 1), 'hr': (0, 0)}
FEE_LOCK = {'billing': {'cur': 'Billing needs the current fee to send invoices'}}

# ---- closed cases
CLOSED_MODES = ['all', 'own', 'none']
CLOSED_DEFAULT = {'caller': 'own', 'process': 'own', 'cpa': 'own', 'billing': 'own', 'support': 'all', 'compliance': 'all', 'hr': 'none'}
GRACE_DAYS = [0, 3, 7, 30]

# ---- IRS status
IRS_MODES = ['edit', 'view', 'none']
IRS_DEFAULT = {'caller': 'view', 'process': 'view', 'cpa': 'edit', 'billing': 'view', 'support': 'edit', 'compliance': 'view', 'hr': 'none'}


_local = threading.local()


def begin_request():
    """While a request runs, each rule is read from the database once (a case list asks for the same rule for every case). Outside a request nothing is kept."""
    _local.cache = {}


def end_request():
    _local.cache = None


def _get(key):
    kept = getattr(_local, 'cache', None)
    if kept is not None and key in kept:
        return kept[key]
    row = Rule.objects.filter(key=key).first()
    data = row.data if row else {}
    if kept is not None:
        kept[key] = data
    return data


def _put(key, data, by):
    Rule.objects.update_or_create(key=key, defaults={'data': data, 'updated_by': by})
    kept = getattr(_local, 'cache', None)
    if kept is not None:
        kept.pop(key, None)


# ---------- fees
def fee_settings():
    saved = _get('fee')
    out = {}
    for t in TEAM_KEYS:
        cur, prev = FEE_DEFAULT[t]
        s = saved.get(t, {})
        out[t] = {'cur': bool(s.get('cur', cur)), 'prev': bool(s.get('prev', prev))}
        if FEE_LOCK.get(t, {}).get('cur'):
            out[t]['cur'] = True
    return out


def can_see_fee(profile, kind):
    """kind is 'cur' or 'prev'. Owner always; clients never go through here (the portal has its own data)."""
    if profile.role == Role.OWNER:
        return True
    return bool(fee_settings().get(profile.role, {}).get(kind))


def save_fees(data, by):
    clean = {}
    for t in TEAM_KEYS:
        s = data.get(t) or {}
        clean[t] = {'cur': bool(s.get('cur')), 'prev': bool(s.get('prev'))}
        if t in FEE_LOCK:
            clean[t]['cur'] = True
    _put('fee', clean, by)


# ---------- closed cases
def closed_settings():
    s = _get('closed')
    teams = {t: (s.get('teams', {}).get(t) if s.get('teams', {}).get(t) in CLOSED_MODES else CLOSED_DEFAULT[t]) for t in TEAM_KEYS}
    users = {str(k): v for k, v in (s.get('users') or {}).items() if v in CLOSED_MODES}
    grace = s.get('grace', 7)
    return {'teams': teams, 'users': users, 'grace': grace if grace in GRACE_DAYS else 7}


def closed_mode(profile):
    c = closed_settings()
    return c['users'].get(str(profile.pk)) or c['teams'].get(profile.role, 'all')


def save_closed(data, by):
    teams = {t: data.get('teams', {}).get(t) for t in TEAM_KEYS}
    users = data.get('users') or {}
    if any(v not in CLOSED_MODES for v in teams.values()) or any(v not in CLOSED_MODES for v in users.values()):
        raise ValueError('Pick All, Only their own, or Hidden.')
    if data.get('grace') not in GRACE_DAYS:
        raise ValueError('Pick a grace period from the list.')
    known = set(map(str, Profile.objects.filter(pk__in=[int(k) for k in users if str(k).isdigit()]).values_list('pk', flat=True)))
    _put('closed', {'teams': teams, 'users': {str(k): v for k, v in users.items() if str(k) in known}, 'grace': data['grace']}, by)


def hide_closed(profile, queryset):
    """The cases this person may see, with closed ones removed when the rule says so."""
    from cases.models import Case, CaseEvent  # imported here: cases imports this module

    if profile.role == Role.OWNER:
        return queryset
    mode = closed_mode(profile)
    if mode == 'all':
        return queryset
    keep = ~Q(status='closed')
    grace = closed_settings()['grace']
    if grace:
        keep |= Q(closed_at__gte=timezone.now() - timedelta(days=grace))
    if mode == 'own':
        worked = list(CaseEvent.objects.filter(by=profile).values_list('case_id', flat=True))
        keep |= Q(agent=profile) | Q(review_cpa=profile) | Q(exec_cpa=profile) | Q(pk__in=worked)
    return queryset.filter(keep)


# ---------- in-house tickets: who sees which (everyone always sees what they raised or what was raised to them)
INHOUSE_MODES = ['mine', 'team', 'all']
INHOUSE_ROLES = [Role.CALLER, Role.PROCESS, Role.CPA, Role.BILLING, Role.SUPPORT, Role.COMPLIANCE, Role.HR]


def inhouse_settings():
    saved = _get('inhouse')
    return {r.value: (saved.get(r.value) if saved.get(r.value) in INHOUSE_MODES else 'mine') for r in INHOUSE_ROLES}


def inhouse_mode(profile):
    if profile.role == Role.OWNER:
        return 'all'
    return inhouse_settings().get(profile.role, 'mine')


def save_inhouse(data, by):
    clean = {r.value: data.get(r.value) for r in INHOUSE_ROLES}
    if any(v not in INHOUSE_MODES for v in clean.values()):
        raise ValueError('Pick one of the three choices.')
    _put('inhouse', clean, by)


# ---------- IRS status
def irs_settings():
    saved = _get('irs')
    return {t: (saved.get(t) if saved.get(t) in IRS_MODES else IRS_DEFAULT[t]) for t in TEAM_KEYS}


def irs_mode(profile):
    if profile.role == Role.OWNER:
        return 'edit'
    m = irs_settings().get(profile.role, 'none')
    return 'view' if profile.role == Role.COMPLIANCE and m == 'edit' else m  # Compliance is read-only


def save_irs(data, by):
    clean = {t: data.get(t) for t in TEAM_KEYS}
    if any(v not in IRS_MODES for v in clean.values()):
        raise ValueError('Pick Can update, View only, or Hidden.')
    _put('irs', clean, by)
