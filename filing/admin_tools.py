"""Admin tools around a case's end of life: reassigning a CPA's open files, and the archive of closed files. Owner only."""
import csv
import io
import json

from datetime import datetime, time

from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status as http
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio

from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from cases.models import Case, CaseEvent, CaseStatus, CpaFirm, RefundStatus
from signin.staff import IsOwner
from work.models import Notification, Task

from .models import PastFile

CPA_STAGES = [CaseStatus.CPA_REVIEW, CaseStatus.BILLING, CaseStatus.INVOICED, CaseStatus.PAID, CaseStatus.IN_PROGRESS, CaseStatus.ESIGN, CaseStatus.VERIFIED]
REASONS = ['On leave', 'Left the firm', 'Workload balance', 'Specialist needed']


def current_cpa(case):
    """The CPA a file is with right now: the reviewing CPA while it is being quoted, the filing CPA after payment."""
    return case.review_cpa if case.status == CaseStatus.CPA_REVIEW else (case.exec_cpa or case.review_cpa)


def cpas():
    return Profile.objects.filter(role=Role.CPA).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')


def open_files(cpa):
    cases = Case.objects.filter(status__in=CPA_STAGES).select_related('lead', 'review_cpa', 'exec_cpa')
    return [c for c in cases if current_cpa(c) and current_cpa(c).pk == cpa.pk]


class CanChangeCpa(BasePermission):
    """The Owner, and any role the Owner switched on under Roles & permissions → Change a file's CPA."""
    message = 'Your role can’t change a file’s CPA.'

    def has_permission(self, request, view):
        u = request.user
        return getattr(u, 'role', None) == Role.OWNER or bool(getattr(u, 'role', None) and has(u, 'case.cpaChange'))


class CpaFilesView(APIView):
    """Each CPA with how many open files they hold, and (for the chosen CPA) the files themselves."""

    permission_classes = APIView.permission_classes + [CanChangeCpa]

    def get(self, request):
        people = list(cpas())
        counts = {p.pk: 0 for p in people}
        for c in Case.objects.filter(status__in=CPA_STAGES).select_related('review_cpa', 'exec_cpa'):
            who = current_cpa(c)
            if who and who.pk in counts:
                counts[who.pk] += 1
        chosen = next((p for p in people if str(p.pk) == request.query_params.get('cpa')), people[0] if people else None)
        files = [{'id': c.case_id, 'file_no': c.file_no or c.case_id, 'name': c.lead.name, 'tax_year': c.tax_year, 'status': c.status, 'status_label': c.get_status_display(),
                  'since': c.status_since} for c in sorted(open_files(chosen), key=lambda c: c.status_since)] if chosen else []
        return Response({'cpas': [{'id': p.pk, 'name': p.full_name, 'open': counts[p.pk]} for p in people], 'cpa': chosen.pk if chosen else None, 'files': files, 'reasons': REASONS})


class MoveCpaFilesView(APIView):
    """Move chosen open files from one CPA to another. The history of each file, both CPAs and the audit log are told."""

    permission_classes = APIView.permission_classes + [CanChangeCpa]

    @transaction.atomic
    def post(self, request):
        d = request.data
        old = Profile.objects.filter(pk=d.get('from'), role=Role.CPA).first()
        new = Profile.objects.filter(pk=d.get('to'), role=Role.CPA).exclude(status=Profile.Status.DEACTIVATED).first()
        reason = d.get('reason')
        ids = d.get('cases')
        if not old or not new or old.pk == new.pk:
            return Response({'detail': 'Pick two different CPAs.'}, status=http.HTTP_400_BAD_REQUEST)
        if reason not in REASONS:
            return Response({'detail': 'Pick a reason.'}, status=http.HTTP_400_BAD_REQUEST)
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'Tick at least one file.'}, status=http.HTTP_400_BAD_REQUEST)
        mine = {c.case_id: c for c in open_files(old)}
        chosen = [mine[i] for i in ids if i in mine]
        if len(chosen) != len(set(ids)):
            return Response({'detail': 'Some of those files are not open with the first CPA any more. Reload and try again.'}, status=http.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        for c in chosen:
            if c.status == CaseStatus.CPA_REVIEW or not c.exec_cpa_id:
                c.review_cpa = new
            if c.exec_cpa_id:
                c.exec_cpa = new
            c.save(update_fields=['review_cpa', 'exec_cpa'])
            CaseEvent.objects.create(case=c, kind='work', text=f'CPA changed from {old.full_name} to {new.full_name} · {reason}', by=request.user, at=now)
            Task.objects.filter(lead=c.lead, assignee=old, done=False).update(assignee=new)  # their to-do moves with the file
        n = len(chosen)
        Notification.objects.create(recipient=new, text=f'{n} file{"s" if n > 1 else ""} moved to you from {old.full_name} ({reason})')
        Notification.objects.create(recipient=old, text=f'{n} of your file{"s" if n > 1 else ""} moved to {new.full_name} ({reason})')
        audit.record(request, 'admin.cpa_move', f'Moved {n} CPA file{"s" if n > 1 else ""}: {old.full_name} to {new.full_name} · {reason}')
        return Response({'moved': n})


# ---- the archive of closed files ----

def firm_of(file_no, firms):
    return next((f for f in firms if (file_no or '').startswith(f.prefix + '-')), None)


def archive_row(c, firms=()):
    f = getattr(c, 'filing_record', None)
    firm = firm_of(c.file_no, firms)
    inv = getattr(c, 'invoice', None)
    cpa = c.exec_cpa or c.review_cpa
    return {'id': c.case_id, 'file_no': c.file_no or c.case_id, 'lead_id': c.lead.lead_id, 'name': c.lead.name, 'email': c.lead.email, 'phone': c.lead.phone,
            'ret': f'REG-{c.tax_year}', 'year': c.tax_year, 'refund': c.refund_status or '', 'fee': float(inv.total) if inv else None,
            'closed': c.closed_at or c.status_since, 'agent': c.agent.full_name if c.agent else '', 'cpa': cpa.full_name if cpa else '',
            'filed_by': f.method if f else 'E-file', 'cpa_firm': firm.name if firm else '', 'firm_id': firm.pk if firm else None}


def past_row(p, firms=()):
    """An old file brought in from the sheet, shown like a closed case."""
    firm = firm_of(p.file_no, firms)
    closed = timezone.make_aware(datetime.combine(p.filed_on, time())) if p.filed_on else p.imported_at
    return {'id': f'PAST-{p.pk}', 'file_no': p.file_no, 'lead_id': p.lead_code or '—', 'name': p.name, 'email': p.email, 'phone': p.phone,
            'ret': f'{p.kind}-{p.year}' + (f' · {p.file_type}' if p.file_type else ''), 'year': p.year, 'refund': p.refund, 'fee': None, 'closed': closed,
            'agent': p.agent_name, 'cpa': '', 'filed_by': 'E-file', 'cpa_firm': firm.name if firm else '', 'firm_id': firm.pk if firm else None, 'imported': True}


def everything(firms):
    """Show closed cases and imported history together, newest first."""
    rows = [archive_row(c, firms) for c in closed_cases()] + [past_row(p, firms) for p in PastFile.objects.all()]
    return sorted(rows, key=lambda r: r['closed'], reverse=True)


def closed_cases():
    return (Case.objects.filter(status=CaseStatus.CLOSED).select_related('lead', 'agent', 'review_cpa', 'exec_cpa', 'invoice', 'filing_record')
            .order_by('-closed_at', '-status_since'))


class ArchiveView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        firms = list(CpaFirm.objects.all())
        rows = everything(firms)
        return Response({'rows': rows, 'refunds': {**dict(RefundStatus.choices), 'due': 'Due', 'nil': 'Nil'}, 'firms': [{'id': f.pk, 'name': f.name} for f in firms]})


class ArchiveFileView(APIView):
    """One closed file with everything in it, for the printable case file. Opening it is logged."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request, case_id):
        if case_id.upper().startswith('PAST-'):
            p = PastFile.objects.filter(pk=case_id[5:] if case_id[5:].isdigit() else 0).first()
            if not p:
                return Response({'detail': 'File not found.'}, status=http.HTTP_404_NOT_FOUND)
            audit.record(request, 'archive.view', 'Opened an archived file', f'{p.file_no} · {p.name}')
            return Response({**past_row(p, list(CpaFirm.objects.all())), 'ssn4': '0000', 'docs': [], 'history': [{'t': p.imported_at, 'text': p.note or 'Imported from the old Google Sheet.'}]})
        c = closed_cases().filter(case_id=case_id.upper()).first()
        if not c:
            return Response({'detail': 'File not found.'}, status=http.HTTP_404_NOT_FOUND)
        details = getattr(c.lead, 'protected', None)
        audit.record(request, 'archive.view', 'Opened an archived file', f'{c.case_id} · {c.lead.name}')
        return Response({**archive_row(c, list(CpaFirm.objects.all())), 'ssn4': details.ssn_last4 if details and details.ssn_last4 else '0000',
                         'docs': [{'name': d.name, 'status': d.get_status_display()} for d in c.docs.all()],
                         'history': [{'t': e.at, 'text': e.text} for e in c.history.order_by('at', 'id')]})


class ArchiveExportView(APIView):
    """The whole archive as a CSV list or a JSON file. Both hold personal details, so each export is logged."""

    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        kind = request.query_params.get('type')
        if kind not in ('csv', 'json', 'xlsx'):
            return Response({'detail': 'Choose Excel, CSV or JSON.'}, status=http.HTTP_400_BAD_REQUEST)
        cases = {c.case_id: c for c in closed_cases()}
        firms = list(CpaFirm.objects.all())
        rows = everything(firms)
        audit.record(request, 'archive.export', f'Exported {len(rows)} archived files as {kind.upper()}', result='alert')
        refund = {**dict(RefundStatus.choices), 'due': 'Due', 'nil': 'Nil'}
        if kind == 'xlsx':
            head = ['File no', 'Lead ID', 'Client', 'Email', 'Phone', 'Filing', 'CPA firm', 'CPA', 'Filed by', 'Refund status', 'Fee', 'Closed']
            body = [[r['file_no'], r['lead_id'], r['name'], r['email'], r['phone'], r['ret'], r['cpa_firm'], r['cpa'], r['filed_by'], refund.get(r['refund'], ''),
                     '' if r['fee'] is None else r['fee'], r['closed'].date().isoformat()] for r in rows]
            return xlsxio.response(xlsxio.build(head, body, 'Filed archive'), f'taxpolis_filed_archive_{timezone.localdate()}.xlsx')
        if kind == 'csv':
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(['File no', 'Lead ID', 'Client', 'Email', 'Phone', 'Filing', 'CPA firm', 'CPA', 'Filed by', 'Refund status', 'Fee', 'Closed'])
            for r in rows:
                cell = lambda v: ("'" + v if isinstance(v, str) and v[:1] in '=+-@' else v)  # a name or note can't run as a spreadsheet formula
                w.writerow([cell(x) for x in [r['file_no'], r['lead_id'], r['name'], r['email'], r['phone'], r['ret'], r['cpa_firm'], r['cpa'], r['filed_by'], refund.get(r['refund'], ''),
                                              '' if r['fee'] is None else r['fee'], r['closed'].date().isoformat()]])
            res = HttpResponse(out.getvalue(), content_type='text/csv')
        else:
            data = [{**r, 'closed': r['closed'].isoformat(), 'docs': [{'name': d.name, 'status': d.status} for d in cases[r['id']].docs.all()] if r['id'] in cases else [],
                     'history': [{'at': e.at.isoformat(), 'text': e.text} for e in cases[r['id']].history.order_by('at', 'id')] if r['id'] in cases else []} for r in rows]
            res = HttpResponse(json.dumps(data, indent=2), content_type='application/json')
        res['Content-Disposition'] = f'attachment; filename="taxpolis_filed_archive_{timezone.localdate()}.{kind}"'
        return res
