import csv

from accounts import phones

from django.db.models import Q
from django.http import HttpResponse
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio

from accounts.models import Role
from leads.models import Lead, Status

from . import core
from .models import AuditEntry

# The screen's filter chips: which entries each one shows.
KINDS = {
    'all': Q(),
    'ssn': Q(action__startswith='ssn.'),
    'export': Q(action__startswith='export.'),
    'login': Q(action__startswith='login.'),
    'blocked': Q(result='blocked'),
    'sign': Q(action__startswith='sign.') | Q(action__startswith='payment.'),
}
LIMIT = 100


class CanSeeAuditLog(BasePermission):
    message = 'Only the Owner and Compliance can open the audit log.'

    def has_permission(self, request, view):
        return getattr(request.user, 'role', None) in (Role.OWNER, Role.COMPLIANCE)


def entry_json(e):
    return {
        'id': e.id, 'at': e.at, 'user_id': e.user_id, 'user': e.user_label or 'Unknown', 'action': e.action,
        'event': e.event, 'record': e.record, 'result': e.result, 'ip': e.ip,
    }


def filtered(request):
    kind = request.query_params.get('kind', 'all')
    q = (request.query_params.get('q') or '').strip()
    qs = AuditEntry.objects.filter(KINDS.get(kind, KINDS['all']))
    if q:
        qs = qs.filter(Q(user_label__icontains=q) | Q(event__icontains=q) | Q(record__icontains=q))
    return qs


class AuditListView(APIView):
    """The newest entries (filtered), the count for each filter, and the DNC and consent summary."""

    permission_classes = APIView.permission_classes + [CanSeeAuditLog]

    def get(self, request):
        dnc = Lead.objects.filter(status=Status.DNC).order_by('name')
        return Response({
            'results': [entry_json(e) for e in filtered(request)[:LIMIT]],
            'counts': {k: AuditEntry.objects.filter(f).count() for k, f in KINDS.items()},
            'dnc': {
                'total': dnc.count(), 'no_call_consent': Lead.objects.filter(consent_call=False).count(),
                'numbers': [{'name': l.name, 'phone': phones.shown(l.phone)} for l in dnc[:20]],
            },
        })


def safe_cell(value):
    # A leading = + - @ can run as a formula when the file is opened in Excel, so keep text harmless.
    return "'" + value if value[:1] in ('=', '+', '-', '@') else value


class AuditExportView(APIView):
    """Everything in the log as a CSV file. The download itself is logged as an alert."""

    permission_classes = APIView.permission_classes + [CanSeeAuditLog]

    def get(self, request):
        entries = AuditEntry.objects.order_by('id')
        p = request.query_params
        who = ''
        if str(p.get('user', '')).isdigit():  # one person's activity (Compliance → Agent activity)
            entries = entries.filter(user_id=int(p['user']))
            who = f' for user {p["user"]}'
        if str(p.get('days', '')).isdigit():
            from datetime import timedelta
            from django.utils import timezone
            entries = entries.filter(at__gte=timezone.now() - timedelta(days=int(p['days'])))
        core.record(request, 'export.audit', 'Exported the audit log' + who, f'{entries.count()} entries', result='alert')
        if p.get('type') == 'xlsx':
            rows = [[e.at.isoformat(), e.user_label, e.action, e.event, e.record, e.result, e.ip or ''] for e in entries.iterator()]
            return xlsxio.response(xlsxio.build(['Time (UTC)', 'User', 'Action', 'Event', 'Record', 'Result', 'IP'], rows, 'Audit log'), 'taxpolis_audit_log.xlsx')
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="taxpolis_audit_log.csv"'
        w = csv.writer(response)
        w.writerow(['Time (UTC)', 'User', 'Action', 'Event', 'Record', 'Result', 'IP'])
        for e in entries.iterator():
            w.writerow([e.at.isoformat(), safe_cell(e.user_label), e.action, safe_cell(e.event), safe_cell(e.record), e.result, e.ip or ''])
        return response


class AuditVerifyView(APIView):
    """Check the chain: has any entry been changed or removed?"""

    permission_classes = APIView.permission_classes + [CanSeeAuditLog]

    def get(self, request):
        ok, checked, bad = core.verify()
        return Response({'ok': ok, 'checked': checked, 'first_bad_id': bad})
