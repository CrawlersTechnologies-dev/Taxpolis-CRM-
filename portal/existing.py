"""Admin -> Client logins: bring today's clients into the system from their own sheets, then send them portal logins. Owner only.

The sheet can be the client's working workbook: several tabs (files, billing, filing), one client on many rows, file numbers in brackets like (TP-0984),
Lead IDs, and mobile or email left blank to be filled in later. Rows with the same Lead ID (or email, or mobile) are one client; the newest file number is
current and the rest become old file numbers.
A client is matched to an existing one by Lead ID, file number (current or old), email (main or alternate), then mobile. A client that matches two different
people is held, never merged. A match only fills blanks and adds file numbers; it never overwrites.
A client who is new, or who has no file yet, gets a closed file for the tax year in the sheet, so the portal knows them and returning-client checks see them.
"""
import re

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio

from audit import core as audit
from cases.filetypes import OLD_ANY_RE, OLD_NO_RE, clean_old_nos, old_list
from cases.models import Case, CaseEvent, CaseStatus, current_tax_year
from leads import importer
from leads.models import Lead, LeadEvent, LeadSource, phone_key
from signin.models import AuthEvent
from signin.staff import IsOwner

from .models import ClientInvite

SOURCE_NAME, SOURCE_PREFIX = 'Existing client', 'EX'
SAMPLE = [['Lead ID', 'Name', 'Mobile', 'Email', 'Old file no', 'File no', 'Filing type'],
          ['REF-257', 'Niroj Nayak', '+1 (408) 555-0162', 'niroj@example.com', 'TP-0732, TP-0986', 'TP-0987', 'REG-2025'],
          ['EX-089', 'Chandrakanth Reddy', '', '', 'TP-0703', 'TP-0985', 'AMD-2024']]
FILING_RE = re.compile(r'\b(REG|AMD)\b\D{0,3}(20\d\d)', re.I)
YEAR_RE = re.compile(r'(20\d\d)')
LEAD_ID_RE = re.compile(r'^[A-Z]{1,6}-\d{1,7}$')


def _name_key(s):
    return re.sub(r'[^a-z]', '', (s or '').lower())


def clean_file_no(raw):
    """A file number as typed in the client's sheets: '(TP-0984)', 'tp 0984' and 'TP-0984' are the same."""
    no = re.sub(r'\s+', ' ', str(raw or '').strip().strip('()[]{}"\'').strip()).upper()
    m = re.fullmatch(r'TP\s*-?\s*(\d{1,6})', no)
    return f'TP-{m.group(1).zfill(4)}' if m else no


def _split_old(raw):
    return [clean_file_no(x) for x in re.split(r'[,;\n]', raw or '') if clean_file_no(x)]


def clean_name(raw):
    name = re.sub(r'\s+', ' ', str(raw or '')).strip()
    return name.title() if name and name == name.upper() else name  # SHAILAJA REDDY -> Shailaja Reddy


def _number(no):
    m = re.search(r'(\d+)\D*$', no)
    return int(m.group(1)) if m else -1


def read_sheets(upload):
    """[(sheet name, rows of text)] for an Excel workbook (every visible tab) or a CSV (one sheet)."""
    if upload.size > importer.MAX_BYTES:
        raise importer.CsvProblem(f'“{upload.name}” is larger than 2 MB. Split it into smaller files.')
    raw = upload.read()
    if xlsxio.looks_like_xlsx(raw):
        try:
            return xlsxio.read_sheets(raw, upload.name, importer.MAX_ROWS, importer.MAX_BYTES)
        except xlsxio.XlsxProblem as err:
            raise importer.CsvProblem(str(err))
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise importer.CsvProblem(f'“{upload.name}” is not a CSV or Excel (.xlsx) file.')
    import csv
    import io
    return [('file', [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)])]


def parse(sheets, name):
    """One dict per spreadsheet row, from every tab that has a name column and a file-number or lead-ID column."""
    out = []
    for title, rows in sheets:
        if len(rows) < 2:
            continue
        header = [re.sub(r'\s+', ' ', h.strip().lower()) for h in rows[0]]
        squash = [re.sub(r'[^a-z]', '', h) for h in header]
        alt = lambda h: bool(re.search(r'\b(alt|alternate|alternative|secondary|other|second|2nd)\b|2$', h))

        def find(test, want_alt=None):
            return next((i for i, h in enumerate(header) if test(h) and (want_alt is None or alt(h) == want_alt)), -1)
        cols = {
            'name': find(lambda h: 'name' in h),
            'phone': find(lambda h: any(k in h for k in ('phone', 'mobile', 'contact')), False),
            'alt_phone': find(lambda h: any(k in h for k in ('phone', 'mobile', 'contact')), True),
            'email': find(lambda h: 'mail' in h, False), 'alt_email': find(lambda h: 'mail' in h, True),
            'lead_id': next((i for i, h in enumerate(squash) if h in ('leadid', 'id', 'leadno', 'leadnumber')), -1),
            'old': next((i for i, h in enumerate(header) if 'old' in h and 'file' in h), -1),
            'file_no': next((i for i, h in enumerate(squash) if h in ('fileno', 'newfileno', 'filenumber', 'currentfileno', 'newfilenumber')), -1),
            'filing': next((i for i, h in enumerate(squash) if h in ('filingtype', 'file', 'filing', 'returntype')), -1),
            'year': next((i for i, h in enumerate(header) if 'year' in h), -1),
            'staff': next((i for i, h in enumerate(header) if h in ('staff', 'agent', 'handled by')), -1),
            'visa': find(lambda h: 'visa' in h), 'state': find(lambda h: h == 'state'),
        }
        if cols['name'] < 0 or (cols['file_no'] < 0 and cols['lead_id'] < 0):
            if len(sheets) == 1:
                raise importer.CsvProblem(f'We couldn’t find a Name column and a File no or Lead ID column in “{name}”.')
            continue  # a notes tab, a lists tab...

        def cell(row, key):
            i = cols[key]
            text = row[i].strip() if 0 <= i < len(row) else ''
            return text[1:] if text[:2] in ("'+", "'=", "'-", "'@") else text
        for n, r in enumerate(rows[1:], start=2):
            if not any(c.strip() for c in r):
                continue
            filing, year = cell(r, 'filing'), cell(r, 'year')
            f = FILING_RE.search(filing)
            out.append({'where': f'{title} {n}', 'name': clean_name(cell(r, 'name')), 'phone': cell(r, 'phone'), 'email': cell(r, 'email').lower(),
                        'alt_phone': cell(r, 'alt_phone'), 'alt_email': cell(r, 'alt_email').lower(), 'visa_raw': cell(r, 'visa'), 'state_raw': cell(r, 'state'),
                        'lead_id': re.sub(r'\s+', '', cell(r, 'lead_id')).upper(), 'file_no': clean_file_no(cell(r, 'file_no')),
                        'olds': _split_old(cell(r, 'old')), 'staff': cell(r, 'staff'),
                        'kind': f.group(1).upper() if f else 'REG',
                        'tax_year': int(f.group(2)) if f else int(m.group(1)) if (m := YEAR_RE.search(year or filing)) else None})
    if not out:
        raise importer.CsvProblem(f'“{name}” has no client rows. The first row of each tab needs column names like Name, Lead ID, File no.')
    if len(out) > importer.MAX_ROWS:
        raise importer.CsvProblem(f'“{name}” has {len(out):,} rows. Upload at most {importer.MAX_ROWS:,} at a time.')
    return out


def group(rows):
    """One client per Lead ID (or, with none, per email, mobile or name): the same client on several rows or tabs is one client with a chain of file numbers."""
    clients, index = [], {}
    for r in rows:
        keys = ([('i', r['lead_id'])] if r['lead_id'] else []) + [('e', e) for e in (r['email'], r['alt_email']) if e] \
            + [('p', k) for k in (phone_key(r['phone']), phone_key(r['alt_phone'])) if k]
        if not keys and r['file_no'] and r['olds']:
            keys = [('f', n) for n in r['olds']]
        if not keys:
            keys = [('n', _name_key(r['name']) or r['where'])]
        c = next((index[k] for k in keys if k in index), None)
        if c is None:
            c = {'rows': []}
            clients.append(c)
        c['rows'].append(r)
        for k in keys:
            index.setdefault(k, c)
    return [merge(c['rows']) for c in clients]


def merge(rows):
    first = lambda key: next((r[key] for r in rows if r[key]), '')
    news = [r['file_no'] for r in rows if r['file_no']]
    olds = list(dict.fromkeys(n for r in rows for n in r['olds']))
    ends = [n for n in news if n not in olds]  # the newest file is the one no later row calls "old"
    current = max(ends or news, key=_number) if (ends or news) else ''
    best = next((r for r in rows if r['file_no'] == current), rows[-1])
    return {'where': ' · '.join(r['where'] for r in rows), 'rows_n': len(rows), 'name': max((r['name'] for r in rows), key=lambda n: (n.count(' '), len(n))),
            'phone': first('phone'), 'email': first('email'), 'alt_phone': first('alt_phone'), 'alt_email': first('alt_email'),
            'visa_raw': first('visa_raw'), 'state_raw': first('state_raw'), 'lead_id': first('lead_id'), 'file_no': current,
            'olds': [n for n in dict.fromkeys(olds + news) if n != current], 'staff': ', '.join(dict.fromkeys(r['staff'] for r in rows if r['staff'])),
            'kind': best['kind'], 'tax_year': best['tax_year'] or next((r['tax_year'] for r in rows if r['tax_year']), None)}


def leads_matching(r):
    """Every different existing client this client points at, by Lead ID, file number, email or mobile: {lead: [why, ...]}."""
    found = {}
    if r['lead_id']:
        for lead in Lead.objects.filter(lead_id=r['lead_id']).select_related('case'):
            found.setdefault(lead, []).append('Lead ID')
    nos = ([r['file_no']] if r['file_no'] else []) + r['olds']
    if nos:
        q = Q(case__file_no__in=nos)
        for n in nos:
            q |= Q(case__old_file_nos__regex=r'(^|,)' + re.escape(n) + r'(,|$)')
        for lead in Lead.objects.filter(q).select_related('case'):
            found.setdefault(lead, []).append('file number')
    emails = {e for e in (r['email'], r['alt_email']) if e}
    if emails:
        for lead in Lead.objects.filter(Q(email_key__in=emails) | Q(alt_email_key__in=emails)):
            found.setdefault(lead, []).append('email')
    keys = {k for k in (phone_key(r['phone']), phone_key(r['alt_phone'])) if k}
    if keys:
        for lead in Lead.objects.filter(Q(phone_key__in=keys) | Q(alt_phone_key__in=keys)):
            found.setdefault(lead, []).append('mobile')
    return found


def check(clients):
    """Mark every client: new, update, duplicate (shares a number, email or mobile with an earlier client in the sheet), conflict (matches two people) or invalid."""
    seen = {}
    sources = {s.prefix: s for s in LeadSource.objects.all()}
    for r in clients:
        r['visa'] = importer.match_visa(r['visa_raw'])
        r['state'] = importer.match_state(r['state_raw'])
        key, alt_key = phone_key(r['phone']), phone_key(r['alt_phone'])
        problem = (
            'Missing name' if len(r['name']) < 2 else
            'Mobile needs at least 10 digits' if r['phone'] and len(key) < 10 else
            'Email doesn’t look right' if r['email'] and not importer.EMAIL_RE.match(r['email']) else
            'Alternate mobile needs at least 10 digits' if r['alt_phone'] and len(alt_key) < 10 else
            'Alternate email doesn’t look right' if r['alt_email'] and not importer.EMAIL_RE.match(r['alt_email']) else
            f'Unknown visa “{r["visa_raw"]}”' if r['visa'] is None else
            f'Lead ID “{r["lead_id"]}” should look like REF-257' if r['lead_id'] and not LEAD_ID_RE.match(r['lead_id']) else
            f'“{r["file_no"]}” is not a valid file number' if r['file_no'] and not OLD_ANY_RE.match(r['file_no']) else
            next((f'“{n}” is not a valid old file number' for n in r['olds'] if not OLD_ANY_RE.match(n)), None) or
            ('Add a file number, Lead ID, email or mobile to find this client by' if not (r['file_no'] or r['lead_id'] or r['olds'] or r['email'] or r['phone']) else None)
        )
        r['tax_year'] = r['tax_year'] or current_tax_year()
        mine = ([('f', r['file_no'])] if r['file_no'] else []) + [('e', e) for e in (r['email'], r['alt_email']) if e] + [('p', k) for k in (key, alt_key) if k]
        twin = next((seen[m] for m in mine if m in seen), None)
        r['notes'] = []
        if r['rows_n'] > 1:
            r['notes'].append(f'{r["rows_n"]} rows are the same client: the newest file {r["file_no"] or "number"} is current, the others become old file numbers.')
        if problem:
            r.update(result='invalid', detail=problem)
        elif twin:
            r.update(result='duplicate', detail=f'Shares a file number, email or mobile with {twin}')
        else:
            found = leads_matching(r)
            for m in mine:
                seen[m] = r['where']
            if len(found) > 1:
                r.update(result='conflict', detail='Matches different clients: ' + '; '.join(f'{l.lead_id} {l.name} (by {", ".join(dict.fromkeys(w))})' for l, w in found.items()) + '. Fix the sheet or merge them first.')
            elif found:
                lead, why = next(iter(found.items()))
                r.update(result='update', detail=f'Existing {lead.lead_id} {lead.name} (matched by {", ".join(dict.fromkeys(why))})', match=lead.lead_id)
                if _name_key(lead.name) != _name_key(r['name']):
                    r['notes'].append(f'Name differs: the sheet says “{r["name"]}”, the CRM has “{lead.name}”. The CRM name is kept.')
                case = getattr(lead, 'case', None)
                if case is None:
                    r['notes'].append('Has no file yet: a closed file will be added.')
                elif r['file_no'] and r['file_no'] != case.file_no:
                    r['notes'].append(f'File {case.file_no} stays current; {r["file_no"]} is added as an old file number.')
            elif r['lead_id'] and r['lead_id'].split('-')[0] not in sources:
                r.update(result='invalid', detail=f'The Lead ID prefix “{r["lead_id"].split("-")[0]}” is not a lead source yet. Add it in Admin → Lead IDs, then upload again.')
            else:
                r.update(result='new', detail='A new client with a closed file.')
            if r['result'] in ('new', 'update'):
                if not r['email']:
                    r['notes'].append('No email yet: this client can’t sign in to the portal until an email is added.')
                if not r['phone'] and r['result'] == 'new':
                    r['notes'].append('No mobile yet.')
    return clients


def load(upload):
    return check(group(parse(read_sheets(upload), upload.name)))


def preview(upload):
    clients = load(upload)
    counts = {k: sum(r['result'] == k for r in clients) for k in ('new', 'update', 'duplicate', 'conflict', 'invalid')}
    rows = [{'row': r['where'], 'name': r['name'], 'file_no': r['file_no'], 'old_nos': r['olds'], 'lead_id': r['lead_id'], 'email': r['email'], 'phone': r['phone'],
             'tax_year': r['tax_year'], 'result': r['result'], 'detail': r['detail'], 'notes': r['notes']} for r in clients]
    return {'file_name': upload.name, 'rows': rows, 'counts': dict(counts, rows=len(clients))}


def _file_numbers(r):
    """(the file number for a new file, the old numbers to keep). A file number in an older format is kept as an old number and the file gets a fresh TP number."""
    current = r['file_no'] if r['file_no'] and OLD_NO_RE.match(r['file_no']) else ''
    return current, r['olds'] + ([r['file_no']] if r['file_no'] and not current else [])


def _add_olds(case, numbers):
    merged = clean_old_nos(old_list(case) + [n for n in numbers if n], own_file_no=case.file_no)
    if merged != old_list(case):
        case.old_file_nos = ','.join(merged)
        case.save(update_fields=['old_file_nos'])


@transaction.atomic
def run_import(upload, by):
    checked = load(upload)
    source, _ = LeadSource.objects.get_or_create(name=SOURCE_NAME, defaults={'prefix': SOURCE_PREFIX})
    made = updated = 0
    now = timezone.now()
    for r in checked:
        if r['result'] not in ('new', 'update'):
            continue
        current, olds = _file_numbers(r)
        note = f'from {upload.name} by {by.full_name}' + (f' · staff on the sheet: {r["staff"]}' if r['staff'] else '')
        if r['result'] == 'new':
            prefix = r['lead_id'].split('-')[0] if r['lead_id'] else ''
            src = LeadSource.objects.get(prefix=prefix) if prefix else source
            lead = Lead.objects.create(lead_id=r['lead_id'] or LeadSource.allocate_id(source.pk), name=r['name'], phone=r['phone'], phone_key=phone_key(r['phone']),
                                       email=r['email'], email_key=r['email'], alt_phone=r['alt_phone'], alt_phone_key=phone_key(r['alt_phone']),
                                       alt_email=r['alt_email'], alt_email_key=r['alt_email'], visa=r['visa'] or 'H1B', state=r['state'],
                                       source=src, created_by=by, last_touch_at=now)
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, by=by, text='Existing client added ' + note)
            made += 1
        else:
            lead = Lead.objects.get(lead_id=r['match'])
            changed = []
            for field, value in (('phone', r['phone']), ('email', r['email']), ('alt_phone', r['alt_phone']), ('alt_email', r['alt_email'])):
                if value and not getattr(lead, field):  # fill blanks only
                    setattr(lead, field, value)
                    setattr(lead, field + '_key', phone_key(value) if 'phone' in field else value.lower())
                    changed += [field, field + '_key']
            if changed:
                lead.save(update_fields=changed)
                LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=by, text='Blank details filled ' + note)
            updated += 1
        case = Case.objects.filter(lead=lead).first()
        if case is None:
            no = current if current and not Case.objects.filter(file_no=current).exists() else Case.allocate_file_no()
            case = Case.objects.create(case_id=Case.allocate_case_id(), file_no=no, lead=lead, tax_year=r['tax_year'], status=CaseStatus.CLOSED,
                                       return_kind=r['kind'], closed_at=now, status_since=now)
            CaseEvent.objects.create(case=case, kind='created', by=by, text='Earlier file brought in ' + note)
            olds = [n for n in olds if n != no] + ([current] if current and current != no else [])
        elif current and current != case.file_no:
            olds = olds + [current]
        _add_olds(case, olds)
    return {'new': made, 'updated': updated, 'skipped': len(checked) - made - updated}


def login_state(lead):
    email = lead.email_key
    invite = lead.portal_invites.first()
    signed = AuthEvent.objects.filter(kind=AuthEvent.Kind.CLIENT_SIGNED_IN, email=email).order_by('-at').first() if email else None
    return {'invited_at': invite.sent_at if invite else None, 'signed_in_at': signed.at if signed else None}


def client_row(lead):
    case = lead.case
    s = login_state(lead)
    return {'lead_id': lead.lead_id, 'name': lead.name, 'email': lead.email_key, 'phone': lead.phone, 'file_no': case.file_no, 'old_file_nos': old_list(case),
            'tax_year': case.tax_year, 'status': case.get_status_display(), **s,
            'state': 'signed_in' if s['signed_in_at'] else 'invited' if s['invited_at'] else 'no_email' if not lead.email_key else 'not_invited'}


def search(q):
    leads = Lead.objects.filter(case__isnull=False).select_related('case')
    q = (q or '').strip()
    if q:
        digits = re.sub(r'\D', '', q)
        f = (Q(name__icontains=q) | Q(email_key__icontains=q.lower()) | Q(alt_email_key__icontains=q.lower()) | Q(lead_id__icontains=q)
             | Q(case__file_no__icontains=q) | Q(case__old_file_nos__icontains=q.upper()))
        if len(digits) >= 4:
            f |= Q(phone_key__endswith=digits[-10:]) | Q(alt_phone_key__endswith=digits[-10:]) | Q(phone_key__contains=digits)
        leads = leads.filter(f)
    return leads.order_by('name')


def invite_text(lead):
    return (f'Hello {lead.name},\n\nYour Taxpolis client portal is ready. You can see your tax file, upload documents and message us there.\n\n'
            f'How to sign in: open {settings.PORTAL_URL}, enter this email address ({lead.email_key}), and we will email you a 6-digit code. '
            'There is no password to remember.\n\nIf you did not expect this, you can ignore this email.\n\nTaxpolis')


class ExistingPreviewView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        f = request.FILES.get('file')
        if not f:
            raise ValidationError('Choose a CSV or Excel file.')
        try:
            return Response(preview(f))
        except importer.CsvProblem as err:
            raise ValidationError(str(err))


class ExistingSampleView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return xlsxio.response(xlsxio.build(SAMPLE[0], SAMPLE[1:], 'Existing clients'), 'taxpolis_existing_clients_sample.xlsx')


class ExistingRunView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        f = request.FILES.get('file')
        if not f:
            raise ValidationError('Choose a CSV or Excel file.')
        try:
            out = run_import(f, request.user)
        except importer.CsvProblem as err:
            raise ValidationError(str(err))
        audit.record(request, 'portal.clients_import', 'Imported existing clients', f'{f.name}: {out["new"]} new, {out["updated"]} updated, {out["skipped"]} skipped')
        return Response(out)


class ClientLoginsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        rows = [client_row(l) for l in search(request.query_params.get('q'))[:200]]
        counts = {k: sum(r['state'] == k for r in rows) for k in ('not_invited', 'invited', 'signed_in', 'no_email')}
        return Response({'clients': rows, 'counts': counts, 'portal_url': settings.PORTAL_URL})


class InviteView(APIView):
    """Email the portal sign-in instructions to chosen clients (by lead ID) or to every client not yet invited."""
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        ids = request.data.get('lead_ids')
        leads = search(request.query_params.get('q')) if request.data.get('all_not_invited') else Lead.objects.filter(lead_id__in=ids or [], case__isnull=False)
        sent = skipped = 0
        for lead in leads.select_related('case'):
            if not lead.email_key or (request.data.get('all_not_invited') and lead.portal_invites.exists()):
                skipped += 1
                continue
            send_mail('Your Taxpolis client portal login', invite_text(lead), settings.DEFAULT_FROM_EMAIL, [lead.email_key])
            ClientInvite.objects.create(lead=lead, email=lead.email_key, sent_by=request.user)
            sent += 1
        audit.record(request, 'portal.invite', 'Sent client portal login invites', f'{sent} sent, {skipped} skipped')
        return Response({'sent': sent, 'skipped': skipped})
