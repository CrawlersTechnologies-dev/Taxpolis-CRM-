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
MAX_ROWS = 10000  # the client imports and assigns up to 10,000 leads at a time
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

SAMPLE_CSV = """Lead ID,Name,Mobile,Email,Alternate mobile,Alternate email,Visa,State,Source,File no
,Kavya Menon,+1 (512) 555-0187,kavya.m@example.com,,,H1B,Texas,Meta Ads (Facebook / Instagram),
,Rahul Gupta,+1 (408) 555-0162,rahul.g@example.com,+1 (408) 555-0163,,Green card,California,Referral,TP-0359
,Vivek Iyer,+1 (617) 555-0135,vivek.i@example.com,,vivek.work@example.com,OPT / F-1,Other,LinkedIn,
,Tara Singh,+1 (469) 555-0119,tara.s@example.com,,,H1B,TX,Google Ads,
WB-2001,Neha Rao,+1 (206) 555-0144,neha.r@example.com,,,H4 EAD,Washington,,
"""


SAMPLE_ROWS = [line.split(',') for line in SAMPLE_CSV.strip().splitlines()]


def sources_by_key():
    """Every lead source found by its name or its prefix (lower case), for the Source column."""
    out = {}
    for src in LeadSource.objects.all():
        out[src.name.lower()] = src
        out[src.prefix.lower()] = src
    return out


def match_source(raw, lead_id, known):
    """(source, problem): the source named in the Source column, else the one a given Lead ID's prefix belongs to, else None
    (the file's rows then go under "CSV import"). A name may be written in part: "meta", "google", "walk-in"."""
    raw = (raw or '').strip().lower()
    found = known.get(raw) if raw else None
    if raw and not found and len(raw) >= 3:
        part = {src.pk: src for key, src in known.items() if raw in key}
        found = next(iter(part.values())) if len(part) == 1 else None
    if raw and not found:
        names = ', '.join(sorted({s.name for s in known.values()}))
        return None, f'Unknown source “{raw}”. Use one of: {names}'
    by_id = known.get(lead_id.split('-')[0].lower()) if lead_id and '-' in lead_id else None
    if found and by_id and found.pk != by_id.pk:
        return None, f'Lead ID {lead_id} belongs to {by_id.name}, not {found.name}'
    return found or by_id, None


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

    def find(*keys, alt=None, never=()):
        return next((i for i, h in enumerate(header) if any(k in h for k in keys) and not any(n in h for n in never)
                     and (alt is None or is_alt(h) == alt)), -1)

    PHONE = ('phone', 'mobile', 'contact', 'cell', 'whatsapp')  # the client's own sheet says "CONTACT"
    NOT_PHONE = ('name', 'mail', 'person', 'staff', 'date')

    # An optional Lead ID column: a header that reads "Lead ID", "lead_id", "LeadID", "ID", "Lead no" and the like (not "paid", "idea"...).
    id_col = next((i for i, h in enumerate(header) if re.sub(r'[^a-z]', '', h) in ('leadid', 'id', 'leadno', 'leadnumber', 'leadcode')), -1)
    cols = {'name': find('name', never=('file', 'staff', 'agent', 'referr', 'user')), 'phone': find(*PHONE, alt=False, never=NOT_PHONE), 'email': find('mail', alt=False),
            'alt_phone': find(*PHONE, alt=True, never=NOT_PHONE), 'alt_email': find('mail', alt=True),
            'visa': find('visa'), 'state': find('state'), 'lead_id': id_col,
            'source': next((i for i, h in enumerate(header) if re.sub(r'[^a-z]', '', h) in ('source', 'leadsource', 'category', 'leadcategory', 'leadidcategory', 'channel')), -1)}
    # File number columns ("File no", "FileNo", "File_No", "Old file", "File ID", "File #"): an existing client's numbers, kept on the lead.
    file_cols = [i for i, h in enumerate(header) if is_file_col(h)]
    if cols['name'] < 0 or cols['phone'] < 0:
        raise CsvProblem(f'We couldn’t find a name and phone column in “{name}”. '
                           'Rename the headers to “name” and “mobile” (or “contact”).')

    used = {i for i in cols.values() if i >= 0} | set(file_cols)
    # Every other column is kept on the lead as it is (an old client's address, last year's details, remarks...),
    # except private data, which only goes through the encrypted fields (CLAUDE.md security rules).
    extra = [(i, rows[0][i].strip()[:60]) for i, h in enumerate(header) if i not in used and h and not PRIVATE_COL.search(h)]
    private = [rows[0][i].strip() for i, h in enumerate(header) if i not in used and h and PRIVATE_COL.search(h)]

    def details(row):
        return [[h, row[i].strip()[:500]] for i, h in extra if i < len(row) and row[i].strip()]

    def cell(row, key):
        i = cols[key]
        text = row[i].strip() if 0 <= i < len(row) else ''
        return text[1:] if text[:2] in ("'+", "'=", "'-", "'@") else text  # the guard quote the sample file puts before a + number is not part of it

    out = Rows({'row': n, 'name': cell(r, 'name'), 'phone': cell(r, 'phone'), 'email': cell(r, 'email'),
             'alt_phone': cell(r, 'alt_phone'), 'alt_email': cell(r, 'alt_email'),
             'visa_raw': cell(r, 'visa'), 'state_raw': cell(r, 'state'), 'lead_id': cell(r, 'lead_id').upper(), 'source_raw': cell(r, 'source'),
             'file_nos': file_numbers(r, file_cols), 'details': details(r)}
            for n, r in enumerate(rows[1:], start=2))
    out.columns = {'file_numbers': [rows[0][i].strip() for i in file_cols], 'kept': [h for _, h in extra], 'not_imported': private}
    return out


class Rows(list):
    columns = None


PRIVATE_COL = re.compile(r'ssn|itin|social\s*sec|\btin\b|bank|account|acct|a/c|routing|ifsc|iban|swift|card|cvv|password|passcode|\bpin\b|salary|wage|income|passport|aadhaar|aadhar|\bpan\b')


def is_file_col(h):
    c = re.sub(r'[^a-z0-9#]', '', h)
    if 'file' not in c:
        return False
    before, after = c.split('file', 1)
    if not re.fullmatch(r'(old|new|current|client|clients|prev|previous|tax|existing|our)?', before):  # not "profile", "mobile"
        return False
    return after in ('', 's') or bool(re.fullmatch(r'(no|nos|num|number|numbers|id|ids|ref|code|#)\d*', after))


def file_numbers(row, columns):
    """The file numbers in these cells, cleaned: '(TP-0459)' → 'TP-0459', several in one cell split, no repeats."""
    out = []
    for i in columns:
        for part in re.split(r'[,;/\s]+', row[i] if 0 <= i < len(row) else ''):
            part = re.sub(r'[()\[\]]', '', part).strip().upper()
            if part and part not in out and len(part) <= 30:
                out.append(part)
    return ', '.join(out)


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
    known = sources_by_key()
    for r in rows:
        r['visa'] = match_visa(r['visa_raw'])
        r['state'] = match_state(r['state_raw'])
        src, src_problem = match_source(r.get('source_raw'), r.get('lead_id') or '', known)
        r['source'] = (src or known.get('imp')).name if (src or known.get('imp')) else ''
        r['prefix'] = (src or known.get('imp')).prefix if (src or known.get('imp')) else ''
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
            f'Unknown visa “{r["visa_raw"]}”' if r['visa'] is None else
            src_problem
        )
        mine = [('p', k) for k in (key, alt_key) if k] + [('e', e) for e in (email, alt_email) if e]
        dup = next((existing[m] for m in mine if m in existing), None)
        twin = next((seen[m] for m in mine if m in seen), None)
        if problem:
            r.update(result='invalid', detail=problem)
        elif dup:
            r.update(result='duplicate', detail=f'Duplicate of {dup.lead_id} {dup.name}', dup_pk=dup.pk)
        elif twin:
            m = next(m for m in mine if m in seen)
            what = {'p': 'mobile', 'e': 'email'}[m[0]]
            r.update(result='duplicate', detail=f'Same {what} as row {twin} ({m[1]})')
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
    parsed = parse(read_file(upload), upload.name)
    rows = check(parsed)
    counts = {k: sum(r['result'] == k for r in rows) for k in ('new', 'duplicate', 'invalid')}
    adds = sum(1 for r in rows if r.get('dup_pk') and (r.get('file_nos') or r.get('details')))
    shown = [{k: v for k, v in r.items() if k != 'dup_pk'} for r in rows]
    return {'file_name': upload.name, 'rows': shown, 'counts': dict(counts, rows=len(rows)), 'columns': parsed.columns, 'adds_to_existing': adds}


def add_to_existing(rows, by, file_name):
    """A client already in the CRM: add the file's file numbers and other details to their lead (nothing they have is changed)."""
    todo = {}
    for r in rows:
        if r.get('dup_pk') and (r.get('file_nos') or r.get('details')):
            todo.setdefault(r['dup_pk'], []).append(r)
    changed = []
    for lead in Lead.objects.filter(pk__in=todo).select_for_update():
        nos = [x.strip() for x in (lead.old_file_nos or '').split(',') if x.strip()]
        have = {h.lower() for h, _ in (lead.import_details or [])}
        details = list(lead.import_details or [])
        for r in todo[lead.pk]:
            nos += [x.strip() for x in r.get('file_nos', '').split(',') if x.strip() and x.strip() not in nos]
            for h, v in r.get('details', []):
                if h.lower() not in have:
                    details.append([h, v])
                    have.add(h.lower())
        new_nos = ', '.join(dict.fromkeys(nos))
        if new_nos != (lead.old_file_nos or '') or details != (lead.import_details or []):
            lead.old_file_nos, lead.import_details = new_nos, details
            lead.save(update_fields=['old_file_nos', 'import_details'])
            changed.append(lead)
    LeadEvent.objects.bulk_create([LeadEvent(lead=l, kind=LeadEvent.Kind.EDITED, by=by, text=f'File numbers and details added from {file_name} by {by.full_name}')
                                   for l in changed])
    return len(changed)


@transaction.atomic
def run_import(upload, by, assign_to=None, split_between=None):
    """Create the new rows as leads. assign_to: one agent; split_between: a list
    of agents to take turns. Duplicates and invalid rows are skipped."""
    checked = check(parse(read_file(upload), upload.name))
    rows = [r for r in checked if r['result'] == 'new']
    sources = {src.prefix: src for src in LeadSource.objects.all()}
    # Each row goes under its source (from the Source column or its Lead ID's prefix, else CSV import). Rows with their own ID keep it; the rest get
    # the next free number of their source (skipping any number the file itself uses).
    given = {r['lead_id'] for r in rows if r.get('lead_id')}
    ids = {}
    for prefix in {r['prefix'] for r in rows}:
        need = [r for r in rows if r['prefix'] == prefix and not r.get('lead_id')]
        clash = sum(1 for g in given if g.startswith(prefix + '-'))
        spare = iter([i for i in LeadSource.allocate_ids(sources[prefix].pk, len(need) + clash) if i not in given][:len(need)]) if need else iter(())
        for r in need:
            ids[r['row']] = next(spare)
    ids = [r['lead_id'] if r.get('lead_id') else ids[r['row']] for r in rows]
    now = timezone.now()
    leads = Lead.objects.bulk_create([
        Lead(lead_id=lead_id, name=r['name'], phone=r['phone'], phone_key=phone_key(r['phone']),
             email=r['email'], email_key=r['email'].lower(), visa=r['visa'], state=r['state'],
             alt_phone=r['alt_phone'], alt_phone_key=phone_key(r['alt_phone']), alt_email=r['alt_email'], alt_email_key=r['alt_email'].lower(),
             old_file_nos=r.get('file_nos', ''), import_details=r.get('details', []), source=sources[r['prefix']], created_by=by, created_at=now, last_touch_at=now)
        for lead_id, r in zip(ids, rows)
    ])
    leads = list(Lead.objects.filter(lead_id__in=ids).select_related('source').order_by('id'))
    LeadEvent.objects.bulk_create([
        LeadEvent(lead=lead, kind=LeadEvent.Kind.CREATED, by=by,
                  text=f'Imported from {upload.name} by {by.full_name} · source: {lead.source.name}')
        for lead in leads
    ])
    if assign_to:
        services.assign(leads, assign_to, by)
    elif split_between:
        for i, lead in enumerate(leads):
            services.assign([lead], split_between[i % len(split_between)], by)
    updated = add_to_existing(checked, by, upload.name)
    return {'imported': len(leads), 'skipped': len(checked) - len(leads), 'updated': updated, 'lead_ids': [l.lead_id for l in leads]}


def build_template():
    """The demo Excel to download: a Leads sheet with example rows and dropdowns (Source, Visa, State) to overwrite, and a How-to-fill sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    sources = list(LeadSource.objects.all())
    wb = Workbook()
    ws = wb.active
    ws.title = 'Leads'
    ws.append(SAMPLE_ROWS[0])
    for row in SAMPLE_ROWS[1:]:
        ws.append(row)
    fill = PatternFill('solid', fgColor='DCE9FF')
    for c in ws[1]:
        c.font, c.fill = Font(bold=True), fill
    for i, width in enumerate([12, 22, 22, 30, 22, 30, 14, 18, 34, 16], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = width
    ws.freeze_panes = 'A2'

    lists = wb.create_sheet('Lists')  # the values the dropdowns offer
    for r, v in enumerate([x.name for x in sources], start=1):
        lists.cell(row=r, column=1, value=v)
    for r, v in enumerate([v.value for v in Visa], start=1):
        lists.cell(row=r, column=2, value=v)
    for r, v in enumerate(US_STATES + ['Other'], start=1):
        lists.cell(row=r, column=3, value=v)
    lists.sheet_state = 'hidden'
    for col, letter, n in (('I', 'A', len(sources)), ('G', 'B', len(Visa.values)), ('H', 'C', len(US_STATES) + 1)):
        dv = DataValidation(type='list', formula1=f'=Lists!${letter}$1:${letter}${n}', allow_blank=True, showErrorMessage=False)
        ws.add_data_validation(dv)
        dv.add(f'{col}2:{col}10001')

    how = wb.create_sheet('How to fill', 1)
    lines = [
        ('How to fill this sheet', True),
        ('1. Open the "Leads" sheet. Delete the example rows and type your own leads, one per row. Keep the first row (the column names).', False),
        ('2. Name and Mobile are required. Mobile needs at least 10 digits (+1 and spaces are fine).', False),
        ('3. Source (dropdown) decides the lead\'s category and its ID: Meta Ads gives MT-1000, MT-1001…, Referral gives REF-…, and so on. Leave it empty and the lead goes under CSV import (IMP-…).', False),
        ('4. Lead ID is optional. Leave it empty and the CRM makes one from the Source. If you type one (like WB-2001), its letters choose the Source for you.', False),
        ('5. Visa and State are dropdowns. An empty Visa becomes H1B and an empty State becomes Other.', False),
        ('6. Duplicates (same mobile or email as an existing lead) are skipped, and every skipped row is shown with a reason before anything is saved.', False),
        ('7. Save the file (.xlsx), then in the CRM open Lead management → Upload leads and drop it in. You see a preview first and choose the agent to assign.', False),
        ('', False),
        ('Sources and their ID letters', True),
    ] + [(f'{x.name}  →  {x.prefix}-{x.next_number}', False) for x in sources]
    for r, (text, bold) in enumerate(lines, start=1):
        c = how.cell(row=r, column=1, value=text)
        c.font = Font(bold=bold, size=13 if bold else 11)
        c.alignment = Alignment(wrap_text=True, vertical='top')
    how.column_dimensions['A'].width = 110
    wb.active = 0  # open on the Leads sheet
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
