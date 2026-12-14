"""File type, old file numbers and returning-client matching for a case."""
import re

from django.db.models import Q

from filing.models import PastFile
from leads.models import phone_key

from .models import Case, CaseStatus, FileTypeOption

BASE_TYPES = ['Standard', 'Itemized', '1040-NR', 'Schedule E', 'Schedule C', 'Business · LLC', 'Business · S-Corp', 'Business · C-Corp',
              'ITIN (W-7)', 'Tax planning']
OLD_NO_RE = re.compile(r'^[A-Z0-9][A-Z0-9\-/]{2,23}$')  # the current file number: strict
OLD_ANY_RE = re.compile(r'^[A-Z0-9][A-Z0-9\-/._ ]{1,29}$')  # an old file number: a few older files used other formats, so it is looser


def all_types():
    """The built-in types plus any a team member added."""
    extra = [n for n in FileTypeOption.objects.order_by('name').values_list('name', flat=True) if n not in BASE_TYPES]
    return BASE_TYPES + extra


def clean_types(names, by):
    """Checked list of type names. A name nobody has used before becomes a new type for everyone."""
    if not isinstance(names, list):
        raise ValueError('Send the file types as a list.')
    known = {t.lower(): t for t in all_types()}
    out = []
    for raw in names:
        name = re.sub(r'\s+', ' ', str(raw or '')).strip()
        if not name:
            continue
        if len(name) > 40:
            raise ValueError('A file type can be at most 40 characters.')
        if re.search(r'[<>|,]', name):
            raise ValueError('A file type cannot contain < > | or commas.')
        if name.lower() not in known:
            FileTypeOption.objects.create(name=name, added_by=by)
            known[name.lower()] = name
        if known[name.lower()] not in out:
            out.append(known[name.lower()])
    return out


def old_list(case):
    return [x for x in (case.old_file_nos or '').split(',') if x]


def clean_old_nos(values, own_file_no=None):
    """Checked, upper-cased, de-duplicated old file numbers."""
    if not isinstance(values, list):
        raise ValueError('Send the old file numbers as a list.')
    out = []
    for raw in values:
        no = str(raw or '').strip().upper()
        if not no:
            continue
        no = re.sub(r'\s+', ' ', no)
        if not OLD_ANY_RE.match(no):
            raise ValueError(f'"{no}" is not a valid old file number (letters, digits, - / . _ and spaces, up to 30 characters; use commas only between numbers).')
        if no != (own_file_no or '') and no not in out:
            out.append(no)
    return out


def set_old_nos(case, numbers):
    case.old_file_nos = ','.join(numbers)
    case.save(update_fields=['old_file_nos'])


def _name_key(s):
    return re.sub(r'[^a-z]', '', (s or '').lower())


def _why(lead, email, phone, name):
    """Why an earlier file looks like the same client, or ''."""
    emails = {e for e in (lead.email_key, lead.alt_email_key) if e}
    phones = {p for p in (lead.phone_key, lead.alt_phone_key) if len(p) == 10}
    if email and email.strip().lower() in emails:
        return 'same email'
    if phone and phone_key(phone) in phones:
        return 'same phone'
    if _name_key(name) and _name_key(name) == _name_key(lead.name):
        return 'same name'
    return ''


def previous_year(lead, tax_year):
    """The newest earlier-year file of the same client, with the agent who handled it: {year, agent, fileNo} or None."""
    cond = Q(lead__name__iexact=lead.name)
    for e in (lead.email_key, lead.alt_email_key):
        if e:
            cond |= Q(lead__email_key=e) | Q(lead__alt_email_key=e)
    for key in (lead.phone_key, lead.alt_phone_key):
        if len(key) == 10:
            cond |= Q(lead__phone_key=key) | Q(lead__alt_phone_key=key)
    older = (Case.objects.filter(cond, tax_year__lt=tax_year).exclude(lead_id=lead.pk).select_related('agent').order_by('-tax_year').first())
    if older:
        return {'year': older.tax_year, 'agent': older.agent.full_name if older.agent else '', 'fileNo': older.file_no or older.case_id}
    pc = Q(name__iexact=lead.name)
    for e in (lead.email_key, lead.alt_email_key):
        if e:
            pc |= Q(email__iexact=e)
    past = PastFile.objects.filter(pc, year__lt=tax_year).order_by('-year').first()
    if past:
        return {'year': past.year, 'agent': past.agent_name, 'fileNo': past.file_no}
    return None


def matches(case):
    """Earlier files that look like this client: closed files of earlier years and files from the old sheet.
    Files already linked are left out. Newest year first."""
    lead = case.lead
    have = set(old_list(case))
    found = []
    others = Case.objects.exclude(pk=case.pk).filter(status=CaseStatus.CLOSED, tax_year__lt=case.tax_year, file_no__isnull=False).select_related('lead')
    cond = Q(lead__name__iexact=lead.name)
    if lead.email_key:
        cond |= Q(lead__email_key=lead.email_key) | Q(lead__alt_email_key=lead.email_key)
    if lead.alt_email_key:
        cond |= Q(lead__email_key=lead.alt_email_key) | Q(lead__alt_email_key=lead.alt_email_key)
    for key in (lead.phone_key, lead.alt_phone_key):
        if len(key) == 10:
            cond |= Q(lead__phone_key=key) | Q(lead__alt_phone_key=key)
    for o in others.filter(cond):
        if o.file_no in have or o.file_no == case.file_no:
            continue
        why = _why(lead, o.lead.email_key, o.lead.phone, o.lead.name) or _why(lead, o.lead.alt_email_key, o.lead.alt_phone, o.lead.name)
        if why:
            found.append({'fileNo': o.file_no, 'year': o.tax_year, 'name': o.lead.name, 'why': why, 'caseId': o.case_id})
    pc = Q(name__iexact=lead.name)
    for e in (lead.email_key, lead.alt_email_key):
        if e:
            pc |= Q(email__iexact=e)
    for key in (lead.phone_key, lead.alt_phone_key):
        if len(key) == 10:
            pc |= Q(phone__contains=key[-4:])
    for p in PastFile.objects.filter(pc):
        if p.file_no in have or p.file_no == case.file_no or p.year >= case.tax_year:
            continue
        why = _why(lead, p.email, p.phone, p.name)
        if why:
            found.append({'fileNo': p.file_no, 'year': p.year, 'name': p.name, 'why': why, 'caseId': None})
    seen, out = set(), []
    for f in sorted(found, key=lambda f: -f['year']):
        if f['fileNo'] not in seen:
            seen.add(f['fileNo'])
            out.append(f)
    return out


def history(case):
    """This client's files across the years: this one, linked old files (live case or archive), and the same client's other cases."""
    items = [{'fileNo': case.file_no or case.case_id, 'year': case.tax_year, 'status': case.get_status_display(), 'current': True, 'caseId': None}]
    for no in old_list(case):
        c = Case.objects.filter(file_no=no).exclude(pk=case.pk).first()
        if c:
            cpa = c.exec_cpa or c.review_cpa
            items.append({'fileNo': no, 'year': c.tax_year, 'status': c.get_status_display(), 'current': False, 'caseId': c.case_id,
                          'agent': c.agent.full_name if c.agent else '', 'cpa': cpa.full_name if cpa else '', 'ret': c.return_type, 'fileTypes': c.file_types})
            continue
        p = PastFile.objects.filter(file_no=no).first()
        if p:
            items.append({'fileNo': no, 'year': p.year, 'status': 'Filed' + (f' {p.filed_on:%b %d, %Y}' if p.filed_on else ''), 'current': False, 'caseId': None,
                          'agent': p.agent_name, 'cpa': '', 'ret': p.kind, 'fileTypes': [p.file_type] if p.file_type else [], 'refund': p.refund, 'note': p.note})
        else:
            items.append({'fileNo': no, 'year': None, 'status': 'Old file · details not in the CRM', 'current': False, 'caseId': None})
    return sorted(items, key=lambda i: -(i['year'] or 0))


def previous_file(case):
    """The client's file from the year before (the newest earlier-year file linked to this one), or None."""
    earlier = [h for h in history(case) if not h['current'] and h['year'] and h['year'] < case.tax_year]
    return earlier[0] if earlier else None


def search_q(q, can_see_full):
    """Extra case-search conditions: an old file number, or an old-sheet file found by number, name, email or phone
    that belongs to a case (linked by number, or the same client)."""
    cond = Q(old_file_nos__icontains=q)
    digits = ''.join(c for c in q if c.isdigit())
    past = Q(file_no__icontains=q) | Q(old_file_no__icontains=q) | Q(name__icontains=q) | Q(email__icontains=q)
    if can_see_full and len(digits) >= 4:
        past |= Q(phone__contains=digits[-4:])
    for p in PastFile.objects.filter(past)[:30]:
        cond |= Q(old_file_nos__icontains=p.file_no)
        if p.email:
            cond |= Q(lead__email_key=p.email.strip().lower()) | Q(lead__alt_email_key=p.email.strip().lower())
        if can_see_full and len(phone_key(p.phone)) == 10:
            cond |= Q(lead__phone_key=phone_key(p.phone)) | Q(lead__alt_phone_key=phone_key(p.phone))
    return cond
