"""Filtering, counting and paging for the case list, all done in the database, so a screen asks for one page or one stage
instead of downloading every case. The chips on the Case tracker (Open, Needs my action, Overdue, With agent ...) are defined here."""
from datetime import timedelta

from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.utils import timezone

from accounts.models import Role

from .models import CaseStatus, STATUS_STAGE_OWNER

# Days a case may sit in a stage before it counts as overdue (the same numbers the screens use).
LATE_DAYS = {'link_shared': 3, 'resubmission': 2, 'returned': 1, 'submitted': 1, 'cpa_review': 2, 'billing': 1, 'invoiced': 7,
             'paid': 1, 'in_progress': 3, 'esign': 3, 'verified': 2, 'filed': 2}
ROLE_OF = {'agent': Role.CALLER, 'process': Role.PROCESS, 'cpa': Role.CPA, 'billing': Role.BILLING, 'support': Role.SUPPORT}
CHIPS = ['open', 'mine', 'late', 'agent', 'client', 'process', 'cpa', 'billing', 'support', 'closed', 'ret', 'newc']
FILED_CHIPS = ['irs_check', 'not_informed', 'refund', 'due', 'rejected', 'paper']  # the Filed returns screen: IRS, refund and client-informed states
PAGE_MAX = 200


def with_owner(owner):
    return [str(s) for s, o in STATUS_STAGE_OWNER.items() if o == owner]


def chip_q(chip, user, now=None):
    """The condition behind one chip. `mine` follows who may act on a case at its stage."""
    now = now or timezone.now()
    if chip == 'open':
        return ~Q(status=CaseStatus.CLOSED)
    if chip == 'closed':
        return Q(status=CaseStatus.CLOSED)
    if chip == 'ret':  # returning clients: the case has old file numbers
        return ~Q(old_file_nos='')
    if chip == 'newc':
        return Q(old_file_nos='')
    if chip == 'late':
        q = Q(pk__in=[])
        for status, days in LATE_DAYS.items():
            q |= Q(status=status, status_since__lt=now - timedelta(days=days))
        return q
    if chip in ('agent', 'client', 'cpa', 'billing', 'support'):
        return Q(status__in=with_owner(chip))
    if chip == 'process':
        return Q(status=CaseStatus.SUBMITTED)
    if chip == 'irs_check':  # filed 5 or more days ago and the IRS has not accepted it yet
        return Q(filing_record__fed_status__in=['filed', 'received'], filing_record__filed_at__lt=now - timedelta(days=5))
    if chip == 'not_informed':
        return Q(filing_record__isnull=False, filing_record__informed__isnull=True)
    if chip == 'refund':
        return Q(refund_status='refund')
    if chip == 'due':
        return Q(refund_status__in=['due_f', 'due_s', 'due_b'])
    if chip == 'rejected':
        return Q(filing_record__fed_status='rejected') | Q(filing_record__state_status='rejected')
    if chip == 'paper':
        return Q(filing_record__method='Paper filing')
    if chip == 'mine':
        if user.role == Role.OWNER:
            return ~Q(status=CaseStatus.CLOSED) & ~Q(status__in=with_owner('client'))
        mine = Q(pk__in=[])
        for owner, role in ROLE_OF.items():
            if user.role != role:
                continue
            statuses = Q(status__in=with_owner(owner))
            if user.role == Role.CALLER:
                mine |= statuses & Q(agent=user)
            elif user.role == Role.CPA:
                mine |= Q(status=CaseStatus.CPA_REVIEW, review_cpa=user) | Q(status__in=[CaseStatus.IN_PROGRESS, CaseStatus.VERIFIED], exec_cpa=user)
            else:
                mine |= statuses
        return mine
    return None


BUSINESS = '__biz'  # the Business group in the file-type filter: any LLC / S-Corp / C-Corp file, or Schedule C


def is_business(name):
    return name.startswith('Business') or name == 'Schedule C'


def business_types():
    from .filetypes import all_types
    return [t for t in all_types() if is_business(t)]


def has_type(name):
    """Cases whose file types include this name (on the `_ft` text of the list). A name with a character like "·" can be stored
    as is or escaped (\u00b7), depending on the database, so both spellings are matched."""
    import json
    return Q(_ft__icontains=json.dumps(name, ensure_ascii=False)) | Q(_ft__icontains=json.dumps(name))


def file_type_counts(qs, exclude=()):
    """How many cases have each file type, the Business group, and no type yet: for the numbers in the File type filter."""
    shown = qs.exclude(status__in=exclude) if exclude else qs
    out = {}
    biz = none = 0
    for types in shown.values_list('file_types', flat=True):
        types = types or []
        if not types:
            none += 1
        for t in set(types):
            out[t] = out.get(t, 0) + 1
        if any(is_business(t) for t in types):
            biz += 1
    out[BUSINESS], out['__none'] = biz, none
    return out


def apply(qs, params, user):
    """Narrow the list by the query string: status, exclude, chip, file_type, returning, return_kind, extension, year, sort."""
    status = [s for s in (params.get('status') or '').split(',') if s]
    if status:
        qs = qs.filter(status__in=status)
    exclude = [s for s in (params.get('exclude') or '').split(',') if s]
    if exclude:
        qs = qs.exclude(status__in=exclude)
    chip = params.get('chip') or params.get('filter')
    if chip:
        cond = chip_q(chip, user)
        if cond is not None:
            qs = qs.filter(cond)
    ft = (params.get('file_type') or '').strip()
    if ft:
        text = qs.annotate(_ft=Cast('file_types', TextField()))
        if ft == '__none':
            qs = text.filter(_ft='[]')
        elif ft == BUSINESS:
            any_biz = Q(pk__in=[])
            for name in business_types():
                any_biz |= has_type(name)
            qs = text.filter(any_biz)
        else:
            qs = text.filter(has_type(ft))
    ret = params.get('returning')
    if ret == 'yes':
        qs = qs.exclude(old_file_nos='')
    elif ret == 'no':
        qs = qs.filter(old_file_nos='')
    if params.get('return_kind') in ('REG', 'AMD'):
        qs = qs.filter(return_kind=params['return_kind'])
    if params.get('extension') in ('yes', 'no'):
        qs = qs.filter(extension_filed=params['extension'] == 'yes')
    if (params.get('since_days') or '').isdigit():  # changed stage within the last N days
        qs = qs.filter(status_since__gte=timezone.now() - timedelta(days=int(params['since_days'])))
    if (params.get('year') or '').isdigit():
        qs = qs.filter(tax_year=int(params['year']))
    sort = params.get('sort') or 'oldest'
    if sort == 'filed':  # most recently filed first
        return qs.order_by('-filing_record__filed_at', '-status_since', 'id')
    return qs.order_by('-status_since' if sort == 'newest' else 'status_since', 'id')


def page_of(qs, params):
    """(rows, info) for ?page= and ?page_size=. Without ?page the whole list comes back, as before."""
    if not (params.get('page') or '').isdigit():
        rows = list(qs)
        return rows, {'total': len(rows), 'page': 1, 'pages': 1, 'page_size': len(rows)}
    size = min(PAGE_MAX, max(1, int(params['page_size']))) if (params.get('page_size') or '').isdigit() else 25
    total = qs.count()
    pages = max(1, -(-total // size))
    page = min(max(1, int(params['page'])), pages)
    return list(qs[(page - 1) * size:page * size]), {'total': total, 'page': page, 'pages': pages, 'page_size': size}


def counts(qs, user, exclude=(), filed=False):
    """How many cases are at each stage (all of them), and behind each chip (leaving out the stages in `exclude`), for what this person may see."""
    from django.db.models import Count
    by_status = dict(qs.values_list('status').annotate(n=Count('id')))
    shown = qs.exclude(status__in=exclude) if exclude else qs
    return by_status, {c: shown.filter(chip_q(c, user)).count() for c in CHIPS + (FILED_CHIPS if filed else [])}
