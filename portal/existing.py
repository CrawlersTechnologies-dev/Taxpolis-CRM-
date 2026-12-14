"""Admin -> Client logins: bring today's clients into the system from a sheet, then send them portal logins. Owner only.

A sheet row is matched to an existing client by file number (current or old), then email (main or alternate), then mobile (main or alternate).
A row that matches two different people is held, never merged. A match only fills blanks and adds file numbers; it never overwrites.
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
SAMPLE = [['Name', 'Mobile', 'Email', 'Alternate mobile', 'Alternate email', 'File no', 'Old file no', 'Tax year', 'Visa', 'State'],
          ['Kavya Menon', '+1 (512) 555-0187', 'kavya.m@example.com', '', '', 'TP-0310', 'OLD-77, 2022/118', '2025', 'H1B', 'Texas'],
          ['Rahul Gupta', '+1 (408) 555-0162', 'rahul.g@example.com', '+1 (408) 555-0163', '', 'TP-0311', '', '2025', 'Green card', 'California']]


def _name_key(s):
    return re.sub(r'[^a-z]', '', (s or '').lower())


def _split_old(raw):
    return [x.strip() for x in re.split(r'[,;\n]', raw or '') if x.strip()]


def leads_matching(r):
    """Every different existing client this row points at, by file number, email or mobile: {lead: [why, ...]}."""
    found = {}
    nos = ([r['file_no']] if r['file_no'] else []) + [n.upper() for n in _split_old(r['old_nos_raw'])]
    if nos:
        q = Q(case__file_no__in=nos)
        for n in nos:
            q |= Q(case__old_file_nos__regex=r'(^|,)' + re.escape(n) + r'(,|$)')
        for lead in Lead.objects.filter(q).select_related('case'):
            found.setdefault(lead, []).append('file number')
    emails = {e for e in (r['email'].lower(), r['alt_email'].lower()) if e}
    if emails:
        for lead in Lead.objects.filter(Q(email_key__in=emails) | Q(alt_email_key__in=emails)):
            found.setdefault(lead, []).append('email')
    keys = {k for k in (phone_key(r['phone']), phone_key(r['alt_phone'])) if k}
    if keys:
        for lead in Lead.objects.filter(Q(phone_key__in=keys) | Q(alt_phone_key__in=keys)):
            found.setdefault(lead, []).append('mobile')
    return found


def check(rows):
    """Mark every row: new, update, duplicate (twin in the sheet), conflict (matches two people) or invalid."""
    seen = {}
    for r in rows:
        r['visa'] = importer.match_visa(r['visa_raw'])
        r['state'] = importer.match_state(r['state_raw'])
        key, email, alt_email, alt_key = phone_key(r['phone']), r['email'].lower(), r['alt_email'].lower(), phone_key(r['alt_phone'])
        year = int(r['year_raw']) if re.fullmatch(r'20\d\d', r['year_raw'] or '') else None
        olds = [n.upper() for n in _split_old(r['old_nos_raw'])]
        problem = (
            'Missing name' if len(r['name']) < 2 else
            'Mobile needs at least 10 digits' if len(key) < 10 else
            'Email doesn’t look right' if email and not importer.EMAIL_RE.match(email) else
            'Alternate mobile needs at least 10 digits' if r['alt_phone'] and len(alt_key) < 10 else
            'Alternate email doesn’t look right' if alt_email and not importer.EMAIL_RE.match(alt_email) else
            f'Unknown visa “{r["visa_raw"]}”' if r['visa'] is None else
            f'“{r["file_no"]}” is not a valid file number' if r['file_no'] and not OLD_ANY_RE.match(r['file_no']) else
            next((f'“{n}” is not a valid old file number' for n in olds if not OLD_ANY_RE.match(n)), None) or
            ('Tax year should look like 2024' if r['year_raw'] and not year else None)
        )
        r['tax_year'] = year or current_tax_year()
        mine = ([('f', r['file_no'])] if r['file_no'] else []) + [('e', e) for e in (email, alt_email) if e] + [('p', k) for k in (key, alt_key) if k]
        twin = next((seen[m] for m in mine if m in seen), None)
        r['notes'] = []
        if problem:
            r.update(result='invalid', detail=problem)
        elif twin:
            r.update(result='duplicate', detail=f'Same client as row {twin}')
        else:
            found = leads_matching(r)
            for m in mine:
                seen[m] = r['row']
            if len(found) > 1:
                r.update(result='conflict', detail='Matches different clients: ' + '; '.join(f'{l.lead_id} {l.name} (by {", ".join(w)})' for l, w in found.items()) + '. Fix the sheet or merge them first.')
            elif found:
                lead, why = next(iter(found.items()))
                r.update(result='update', detail=f'Existing {lead.lead_id} {lead.name} (matched by {", ".join(dict.fromkeys(why))})', lead_id=lead.lead_id)
                if _name_key(lead.name) != _name_key(r['name']):
                    r['notes'].append(f'Name differs: the sheet says “{r["name"]}”, the CRM has “{lead.name}”. The CRM name is kept.')
                case = getattr(lead, 'case', None)
                if case is None:
                    r['notes'].append('Has no file yet: a closed file will be added.')
                elif r['file_no'] and r['file_no'] != case.file_no:
                    r['notes'].append(f'File {case.file_no} stays current; {r["file_no"]} is added as an old file number.')
            else:
                r.update(result='new', detail='A new client with a closed file.')
            if r['result'] in ('new', 'update') and not r['email']:
                r['notes'].append('No email: this client cannot sign in to the portal until an email is added.')
    return rows


def preview(upload):
    rows = check(importer.parse(importer.read_file(upload), upload.name))
    counts = {k: sum(r['result'] == k for r in rows) for k in ('new', 'update', 'duplicate', 'conflict', 'invalid')}
    return {'file_name': upload.name, 'rows': rows, 'counts': dict(counts, rows=len(rows))}


def _file_numbers(r):
    """(the file number for a new file, the old numbers to keep). A file number in an older format is kept as an old number and the file gets a fresh TP number."""
    current = r['file_no'] if r['file_no'] and OLD_NO_RE.match(r['file_no']) else ''
    olds = _split_old(r['old_nos_raw']) + ([r['file_no']] if r['file_no'] and not current else [])
    return current, olds


def _add_olds(case, numbers, own=None):
    merged = clean_old_nos(old_list(case) + [n for n in numbers if n], own_file_no=case.file_no)
    if merged != old_list(case):
        case.old_file_nos = ','.join(merged)
        case.save(update_fields=['old_file_nos'])


@transaction.atomic
def run_import(upload, by):
    checked = check(importer.parse(importer.read_file(upload), upload.name))
    source, _ = LeadSource.objects.get_or_create(name=SOURCE_NAME, defaults={'prefix': SOURCE_PREFIX})
    made = updated = 0
    now = timezone.now()
    for r in checked:
        if r['result'] not in ('new', 'update'):
            continue
        current, olds = _file_numbers(r)
        if r['result'] == 'new':
            lead = Lead.objects.create(lead_id=LeadSource.allocate_id(source.pk), name=r['name'], phone=r['phone'], phone_key=phone_key(r['phone']),
                                       email=r['email'], email_key=r['email'].lower(), alt_phone=r['alt_phone'], alt_phone_key=phone_key(r['alt_phone']),
                                       alt_email=r['alt_email'], alt_email_key=r['alt_email'].lower(), visa=r['visa'] or 'H1B', state=r['state'],
                                       source=source, created_by=by, last_touch_at=now)
            LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.CREATED, by=by, text=f'Existing client added from {upload.name} by {by.full_name}')
            made += 1
        else:
            lead = Lead.objects.get(lead_id=r['lead_id'])
            changed = []
            for field, value in (('phone', r['phone']), ('email', r['email']), ('alt_phone', r['alt_phone']), ('alt_email', r['alt_email'])):
                if value and not getattr(lead, field):  # fill blanks only
                    setattr(lead, field, value)
                    setattr(lead, field + '_key', phone_key(value) if 'phone' in field else value.lower())
                    changed += [field, field + '_key']
            if changed:
                lead.save(update_fields=changed)
                LeadEvent.objects.create(lead=lead, kind=LeadEvent.Kind.EDITED, by=by, text=f'Blank details filled from {upload.name}')
            updated += 1
        case = Case.objects.filter(lead=lead).first()
        if case is None:
            no = current if current and not Case.objects.filter(file_no=current).exists() else Case.allocate_file_no()
            case = Case.objects.create(case_id=Case.allocate_case_id(), file_no=no, lead=lead, tax_year=r['tax_year'], status=CaseStatus.CLOSED,
                                       closed_at=now, status_since=now)
            CaseEvent.objects.create(case=case, kind='created', by=by, text=f'Earlier file brought in from {upload.name} by {by.full_name}')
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
