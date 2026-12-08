"""Read a CSV of leads, check every row, and import the good ones.

Follows the prototype's Upload leads screen: the header row is matched
loosely (a column containing "name", "phone" or "mobile", "email", "visa",
"state"), duplicates of existing leads are skipped, and every imported lead
gets the "CSV import" source (IMP-…). Rows with a problem are skipped too,
each with a reason.
"""
import csv
import io
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

import xlsxio

from . import services
from .models import US_STATES, Lead, LeadEvent, LeadSource, Visa, phone_key

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
LEAD_ID_RE = re.compile(r'^[A-Z]{1,6}-\d{1,7}$')  # the same shape the "Edit lead ID" screen allows

VISA_ALIASES = {
    'h1b': Visa.H1B, 'h-1b': Visa.H1B, 'h1-b': Visa.H1B, 'h1': Visa.H1B,
    'green card': Visa.GREEN_CARD, 'greencard': Visa.GREEN_CARD, 'gc': Visa.GREEN_CARD,
    'opt / f-1': Visa.OPT, 'opt': Visa.OPT, 'f-1': Visa.OPT, 'f1': Visa.OPT, 'opt/f1': Visa.OPT,
    'h4 ead': Visa.H4_EAD, 'h4-ead': Visa.H4_EAD,
    'h4 / l2': Visa.H4_L2, 'h4': Visa.H4_L2, 'l2': Visa.H4_L2,
    'nri': Visa.NRI, 'us citizen': Visa.CITIZEN, 'citizen': Visa.CITIZEN,
}
STATE_ABBR = {
    'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado',
    'CT': 'Connecticut', 'DE': 'Delaware', 'DC': 'District of Columbia', 'FL': 'Florida', 'GA': 'Georgia',
    'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas',
    'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts',
    'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana',
    'NE': 'Nebraska', 'NV': 'Nevada', 'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico',
    'NY': 'New York', 'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma',
    'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota',
    'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington',
    'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming',
}
STATE_BY_NAME = {s.lower(): s for s in US_STATES}

SAMPLE_CSV = """full_name,mobile,email,visa,state,utm_source
Kavya Menon,+1 (512) 555-0187,kavya.m@example.com,H1B,Texas,webinar
Rahul Gupta,+1 (408) 555-0162,rahul.g@example.com,Green card,California,facebook
Vivek Iyer,+1 (617) 555-0135,vivek.i@example.com,OPT / F-1,Other,linkedin
Tara Singh,+1 (469) 555-0119,tara.s@example.com,H1B,TX,google
"""


SAMPLE_ROWS = [line.split(',') for line in SAMPLE_CSV.strip().splitlines()]


class CsvProblem(Exception):
    """The file as a whole can't be read; the message says why, in plain words."""


def read_file(upload):
    if upload.size > MAX_BYTES:
        raise CsvProblem(f'“{upload.name}” is larger than 2 MB. Split it into smaller files.')
    raw = upload.read()
    if xlsxio.looks_like_xlsx(raw):  # a real Excel file
        try:
            return xlsxio.read_rows(raw, upload.name, MAX_ROWS, MAX_BYTES)
        except xlsxio.XlsxProblem as err:
            raise CsvProblem(str(err))
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CsvProblem(f'“{upload.name}” is not a CSV or Excel (.xlsx) file.')


def parse(text, name):
    rows = text if isinstance(text, list) else [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]  # Excel files arrive as rows already
    if len(rows) < 2:
        raise CsvProblem(f'“{name}” has no data rows. Check that the first row has column names '
                           'and there is at least one lead below it.')
    if len(rows) - 1 > MAX_ROWS:
        raise CsvProblem(f'“{name}” has {len(rows) - 1:,} rows. Upload at most {MAX_ROWS:,} at a time.')
    header = [h.strip().lower() for h in rows[0]]

    is_alt = lambda h: bool(re.search(r'\b(alt|alternate|alternative|secondary|other|second|2nd)\b|2$', h))

    def find(*keys, alt=None):
        return next((i for i, h in enumerate(header) if any(k in h for k in keys) and (alt is None or is_alt(h) == alt)), -1)

    # An optional Lead ID column: a header that reads "Lead ID", "lead_id", "LeadID", "ID", "Lead no" and the like (not "paid", "idea"...).
    id_col = next((i for i, h in enumerate(header) if re.sub(r'[^a-z]', '', h) in ('leadid', 'id', 'leadno', 'leadnumber', 'leadcode')), -1)
    cols = {'name': find('name'), 'phone': find('phone', 'mobile', alt=False), 'email': find('email', alt=False),
            'alt_phone': find('phone', 'mobile', alt=True), 'alt_email': find('email', alt=True),
            'visa': find('visa'), 'state': find('state'), 'lead_id': id_col}
    if cols['name'] < 0 or cols['phone'] < 0:
        raise CsvProblem(f'We couldn’t find a name and phone column in “{name}”. '
                           'Rename the headers to “name” and “mobile”.')

    def cell(row, key):
        i = cols[key]
        return row[i].strip() if 0 <= i < len(row) else ''

    return [{'row': n, 'name': cell(r, 'name'), 'phone': cell(r, 'phone'), 'email': cell(r, 'email'),
             'alt_phone': cell(r, 'alt_phone'), 'alt_email': cell(r, 'alt_email'),
             'visa_raw': cell(r, 'visa'), 'state_raw': cell(r, 'state'), 'lead_id': cell(r, 'lead_id').upper()}
            for n, r in enumerate(rows[1:], start=2)]


def match_visa(raw):
    if not raw:
        return Visa.H1B
    return VISA_ALIASES.get(re.sub(r'\s+', ' ', raw.strip().lower()))


def match_state(raw):
    raw = (raw or '').strip()
    return STATE_ABBR.get(raw.upper()) or STATE_BY_NAME.get(raw.lower()) or 'Other'


def check(rows):
    """Mark each row: new, duplicate (with what) or invalid (with why)."""
    keys = ({phone_key(r['phone']) for r in rows} | {phone_key(r['alt_phone']) for r in rows}) - {''}
    emails = ({r['email'].lower() for r in rows} | {r['alt_email'].lower() for r in rows}) - {''}
    existing = {}
    for lead in Lead.objects.filter(Q(phone_key__in=keys) | Q(alt_phone_key__in=keys) | Q(email_key__in=emails) | Q(alt_email_key__in=emails)).only(
            'lead_id', 'name', 'phone_key', 'email_key', 'alt_phone_key', 'alt_email_key'):
        for k in (lead.phone_key, lead.alt_phone_key):  # an existing lead's alternate counts too
            if k:
                existing.setdefault(('p', k), lead)
        for e in (lead.email_key, lead.alt_email_key):
            if e:
                existing.setdefault(('e', e), lead)
    asked = {r['lead_id'] for r in rows if r.get('lead_id')}
    id_owner = dict(Lead.objects.filter(lead_id__in=asked).values_list('lead_id', 'name')) if asked else {}
    seen, seen_ids = {}, {}
    for r in rows:
        r['visa'] = match_visa(r['visa_raw'])
        r['state'] = match_state(r['state_raw'])
        key, email = phone_key(r['phone']), r['email'].lower()
        alt_key, alt_email = phone_key(r['alt_phone']), r['alt_email'].lower()
        problem = (
            'Missing name' if len(r['name']) < 2 else
            'Phone needs at least 10 digits' if len(key) < 10 else
            'Email doesn’t look right' if email and not EMAIL_RE.match(email) else
            'Alternate mobile needs at least 10 digits' if r['alt_phone'] and len(alt_key) < 10 else
            'Alternate email doesn’t look right' if alt_email and not EMAIL_RE.match(alt_email) else
            'Alternate mobile is the same as the main one' if alt_key and alt_key == key else
            'Alternate email is the same as the main one' if alt_email and alt_email == email else
            f'Unknown visa “{r["visa_raw"]}”' if r['visa'] is None else None
        )
        mine = [('p', k) for k in (key, alt_key) if k] + [('e', e) for e in (email, alt_email) if e]
        dup = next((existing[m] for m in mine if m in existing), None)
        twin = next((seen[m] for m in mine if m in seen), None)
        if problem:
            r.update(result='invalid', detail=problem)
        elif dup:
            r.update(result='duplicate', detail=f'Duplicate of {dup.lead_id} {dup.name}')
        elif twin:
            r.update(result='duplicate', detail=f'Same person as row {twin}')
        elif (bad_id := id_problem(r, id_owner, seen_ids)):
            r.update(result='invalid', detail=bad_id)
        else:
            r.update(result='new', detail='')
            for m in mine:
                seen[m] = r['row']
            if r.get('lead_id'):
                seen_ids[r['lead_id']] = r['row']
    return rows


def id_problem(r, taken, seen_ids):
    """Why the Lead ID given in the file can't be used for this row, or None (a blank ID is fine: the CRM makes one)."""
    given = r.get('lead_id') or ''
    if not given:
        return None
    if not LEAD_ID_RE.match(given):
        return f'Lead ID “{given}” should look like MT-1024 (letters, a dash, a number)'
    if given in taken:
        return f'Lead ID {given} is already used by {taken[given]}'
    if given in seen_ids:
        return f'Lead ID {given} is also in row {seen_ids[given]}'
    return None


def preview(upload):
    rows = check(parse(read_file(upload), upload.name))
    counts = {k: sum(r['result'] == k for r in rows) for k in ('new', 'duplicate', 'invalid')}
    return {'file_name': upload.name, 'rows': rows, 'counts': dict(counts, rows=len(rows))}


@transaction.atomic
def run_import(upload, by, assign_to=None, split_between=None):
    """Create the new rows as leads. assign_to: one agent; split_between: a list
    of agents to take turns. Duplicates and invalid rows are skipped."""
    checked = check(parse(read_file(upload), upload.name))
    rows = [r for r in checked if r['result'] == 'new']
    source = LeadSource.objects.get(prefix='IMP')
    given = {r['lead_id'] for r in rows if r.get('lead_id')}
    # Rows with their own ID keep it; the rest get the next free IMP- numbers (skipping any number the file itself uses).
    auto = sum(1 for r in rows if not r.get('lead_id'))
    clash = sum(1 for g in given if g.startswith('IMP-'))  # numbers we might hand out that the file already uses
    spare = iter([i for i in LeadSource.allocate_ids(source.pk, auto + clash) if i not in given][:auto]) if auto else iter(())
    ids = [r['lead_id'] if r.get('lead_id') else next(spare) for r in rows]
    now = timezone.now()
    leads = Lead.objects.bulk_create([
        Lead(lead_id=lead_id, name=r['name'], phone=r['phone'], phone_key=phone_key(r['phone']),
             email=r['email'], email_key=r['email'].lower(), visa=r['visa'], state=r['state'],
             alt_phone=r['alt_phone'], alt_phone_key=phone_key(r['alt_phone']), alt_email=r['alt_email'], alt_email_key=r['alt_email'].lower(),
             source=source, created_by=by, created_at=now, last_touch_at=now)
        for lead_id, r in zip(ids, rows)
    ])
    leads = list(Lead.objects.filter(lead_id__in=ids).order_by('id'))
    LeadEvent.objects.bulk_create([
        LeadEvent(lead=lead, kind=LeadEvent.Kind.CREATED, by=by,
                  text=f'Imported from {upload.name} by {by.full_name} · source: {source.name}')
        for lead in leads
    ])
    if assign_to:
        services.assign(leads, assign_to, by)
    elif split_between:
        for i, lead in enumerate(leads):
            services.assign([lead], split_between[i % len(split_between)], by)
    return {'imported': len(leads), 'skipped': len(checked) - len(leads), 'lead_ids': [l.lead_id for l in leads]}
