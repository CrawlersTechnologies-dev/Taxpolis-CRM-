"""Admin → Import from sheets: rows pasted from the old Google Sheet.

Files that are filed (or have a file number, or are from an earlier tax year) go into the Filed archive as past files.
Rows that are still open become leads for an agent to work. Every row is checked first; only clean rows are imported, and the
checking is repeated on the server when importing, so the browser's preview is never trusted.
"""
import re
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from audit import core as audit
from cases.models import Case
from leads import services as lead_services
from leads.models import Lead, LeadSource, phone_key
from signin.staff import IsOwner

from .models import PastFile

MAX_CHARS = 400_000
MAX_ROWS = 1000
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
# The column a heading belongs to (matched loosely, like the old sheet's headings).
COLUMNS = {
    'lead': re.compile(r'lead', re.I), 'old': re.compile(r'old', re.I), 'file': re.compile(r'^(new )?file ?no|^file$', re.I), 'staff': re.compile(r'staff', re.I),
    'date': re.compile(r'date', re.I), 'name': re.compile(r'name', re.I), 'phone': re.compile(r'conta|phone|mobile', re.I), 'email': re.compile(r'mail', re.I),
    'filing': re.compile(r'filing type|remarks|^file$|filing', re.I), 'ftype': re.compile(r'file type', re.I), 'ref': re.compile(r'refer', re.I),
    'refund': re.compile(r'refund', re.I), 'efile': re.compile(r'efile|e-file', re.I),
}
FILING = re.compile(r'(REG|AMD|NEC|LLC|K1)[ -]?(\d{4})', re.I)
SAMPLE = ('LEAD ID\tOLD FILE NO\tFILE NO\tSTAFF\tDATE\tNAME\tCONTACT\tMAIL\tREMARKS\tREFERRED BY\tREFUND STATUS\tEFILE STATUS\n'
          'REF-090\t(TP-0459)\t(TP-0359)\tVIVEK\t09-03-2025\tNagisetty hari kalyan\t4787100000\thari.k@gmail.com\tREG-2024\tARJUN PARDASANI\tREFUND\tE FILING DONE\n'
          'EX-2123\t(TP-0296)\t(TP-0364)\tNAINIKA\t09-03-2025\tMOHAMMED UMAR ANSARI\t6081000000\tumar@gmail.com\tLLC-2024\t\tDUE\tE FILING DONE\n'
          'MT-1450\t\t\tAJAY\t11-03-2026\tPAVAN AKSHAY ABHANGE\t5519000000\tpavan@gmail.com\tREG-2025\t\t\t\n'
          'HUB-33941\t\t\tAJAY\t10-03-2026\tPENCHULA PAVAN KUMAR\t4209000000\tppavan@gmail.com\tREG-2025\t\t\t')


def split_lines(text):
    sep = '\t' if '\t' in text.split('\n', 1)[0] else ','
    rows = []
    for line in text.replace('\r', '').split('\n'):
        if line.strip():
            rows.append([c.strip().strip('"').strip() for c in line.split(sep)])
    return rows


def tax_year_now():
    return timezone.localdate().year - 1  # the return being filed now covers last year


def parse_date(text):
    """Day first, as the sheet writes it (09-03-2025 or 9/3/2025). None if it isn't a date."""
    m = re.match(r'^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$', text or '')
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[2]), int(m[1]))
    except ValueError:
        return None


def refund_of(text):
    t = (text or '').strip().lower()
    return 'refund' if t.startswith('refund') else 'due' if t.startswith('due') else 'nil' if t.startswith('nil') else ''


def agent_for(name):
    """The calling agent whose first name is the first word written in the Staff column."""
    first = re.split(r'[/,&]', name or '')[0].strip().split(' ')[0].lower()
    return next((p for p in Profile.objects.filter(role=Role.CALLER).exclude(status=Profile.Status.DEACTIVATED) if first and p.full_name.split()[0].lower() == first), None)


def read(text):
    """Head row, the column each heading was matched to, and every data row with its checks. Nothing is saved here."""
    rows = split_lines(text or '')
    if len(rows) < 2:
        return None
    head, mapping = rows[0], {}
    for i, h in enumerate(head):
        for key, pattern in COLUMNS.items():
            if key not in mapping and pattern.search(h) and not (key == 'file' and re.search('old', h, re.I)) and not (key == 'filing' and re.search(r'file ?no', h, re.I)):
                mapping[key] = i
                break
    cell = lambda r, k: re.sub(r'[()]', '', r[mapping[k]] if k in mapping and mapping[k] < len(r) else '').strip()
    taken = set(Case.objects.exclude(file_no=None).values_list('file_no', flat=True)) | set(PastFile.objects.values_list('file_no', flat=True))
    seen_files, seen_leads, seen_phones, out = set(), set(), set(), []
    for n, r in enumerate(rows[1:MAX_ROWS + 1], 2):
        f = FILING.search(cell(r, 'filing'))
        o = {'row': n, 'lead': cell(r, 'lead').upper(), 'old': cell(r, 'old').upper(), 'file': cell(r, 'file').upper(), 'staff': cell(r, 'staff'), 'date': cell(r, 'date'), 'name': cell(r, 'name'),
             'phone': cell(r, 'phone'), 'email': cell(r, 'email'), 'kind': (f[1] if f else 'REG').upper(), 'year': int(f[2]) if f else tax_year_now(), 'ftype': cell(r, 'ftype'),
             'ref': cell(r, 'ref'), 'refund': refund_of(cell(r, 'refund')), 'efile': cell(r, 'efile'), 'issues': []}
        past = bool(re.search('done|filed', o['efile'], re.I)) or bool(o['file']) or o['year'] < tax_year_now()
        o['action'] = 'archive' if past else 'lead'
        bad = o['issues']
        if not o['name']:
            bad.append('No name')
        elif len(o['name']) > 120:
            bad.append('Name is too long')
        if o['file']:
            if o['file'] in taken:
                bad.append('File no already in the CRM')
            elif o['file'] in seen_files:
                bad.append('File no repeated in this sheet')
            seen_files.add(o['file'])
        if o['email'] and not EMAIL.match(o['email']):
            bad.append('Email looks wrong')
        if past and not o['file']:
            bad.append('A filed return needs a file no')
        if not past:
            digits = re.sub(r'\D', '', o['phone'])
            prefix = o['lead'].split('-')[0] if '-' in o['lead'] else ''
            if len(digits) < 10:
                bad.append('Phone needs 10 digits')
            elif o['lead'] and Lead.objects.filter(lead_id=o['lead']).exists():
                bad.append('Lead ID already exists')
            elif o['lead'] and o['lead'] in seen_leads:
                bad.append('Lead ID repeated in this sheet')
            elif prefix and not LeadSource.objects.filter(prefix=prefix).exists():
                bad.append(f'No lead source with prefix {prefix}')
            elif not prefix and not LeadSource.objects.filter(prefix='IMP').exists():
                bad.append('No lead ID and no IMP source to give one')
            elif phone_key(o['phone']) in seen_phones:
                bad.append('Same phone as an earlier row')
            else:
                dup = lead_services.find_duplicate(o['phone'], o['email'])
                if dup:
                    bad.append(f'Already lead {dup.lead_id}')
            seen_phones.add(phone_key(o['phone']))
            if o['lead']:
                seen_leads.add(o['lead'])
        out.append(o)
    return {'head': head, 'map': {k: head[i] for k, i in mapping.items()}, 'rows': out, 'truncated': len(rows) - 1 > MAX_ROWS}


class SheetInputMixin:
    permission_classes = APIView.permission_classes + [IsOwner]

    def sheet(self, request):
        text = request.data.get('text')
        if not isinstance(text, str) or len(text) > MAX_CHARS:
            return None, Response({'detail': 'Paste the sheet (up to 1000 rows).'}, status=http.HTTP_400_BAD_REQUEST)
        data = read(text)
        if not data:
            return None, Response({'detail': 'Paste the header row and at least one row.'}, status=http.HTTP_400_BAD_REQUEST)
        return data, None


class CheckView(SheetInputMixin, APIView):
    def get(self, request):
        return Response({'sample': SAMPLE})

    def post(self, request):
        data, error = self.sheet(request)
        if error:
            return error
        ready = [r for r in data['rows'] if not r['issues']]
        return Response({**data, 'ready': len(ready), 'archive': sum(r['action'] == 'archive' for r in ready), 'leads': sum(r['action'] == 'lead' for r in ready)})


class ImportView(SheetInputMixin, APIView):
    @transaction.atomic
    def post(self, request):
        data, error = self.sheet(request)
        if error:
            return error
        make_leads = request.data.get('make_leads', True) is not False
        archived = created = skipped = 0
        for r in data['rows']:
            if r['issues']:
                skipped += 1
                continue
            note = (f'Referred by {r["ref"]}. ' if r['ref'] else '') + (f'Old file no {r["old"]}.' if r['old'] else '')
            if r['action'] == 'archive':
                filed = parse_date(r['date']) if re.search('done|filed', r['efile'], re.I) else None
                PastFile.objects.create(file_no=r['file'], old_file_no=r['old'], lead_code=r['lead'], name=r['name'], email=r['email'], phone=r['phone'], kind=r['kind'], year=r['year'],
                                        file_type=r['ftype'], filed_on=filed, refund=r['refund'], agent_name=r['staff'], referred_by=r['ref'], note=note.strip(), imported_by=request.user)
                archived += 1
            elif make_leads:
                prefix = r['lead'].split('-')[0] if '-' in r['lead'] else 'IMP'
                source = LeadSource.objects.get(prefix=prefix)
                data_in = {'name': r['name'], 'phone': r['phone'], 'email': r['email'], 'source': source,
                           'notes': (note + f' Imported from Google Sheets ({source.name}).').strip()}
                if r['lead']:
                    data_in['lead_id'] = r['lead']
                agent = agent_for(r['staff'])
                if agent:
                    data_in['owner'] = agent
                try:
                    lead_services.create_lead(request.user, data_in)
                    created += 1
                except lead_services.DuplicateLead:
                    skipped += 1  # became a duplicate while importing
            else:
                skipped += 1
        audit.record(request, 'admin.sheet_import', f'Imported from Google Sheets: {archived} archived files, {created} leads, {skipped} skipped')
        return Response({'archived': archived, 'leads': created, 'skipped': skipped})
