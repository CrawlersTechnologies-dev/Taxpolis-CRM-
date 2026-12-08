"""The filed return copy: a CPA, Support or the Owner uploads the filed return (PDF) once the return is filed, and the client
downloads it from the portal. It holds the full SSN and bank details, so it is kept exactly like client documents: encrypted on
disk, checked to be a real PDF, and every download (by staff or the client) is written to the audit log."""
import hashlib
import uuid

from django.db import transaction
from django.http import Http404, HttpResponse
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from cases.models import CaseEvent, CaseStatus
from cases.views import get_case
from doclinks import services as store
from portal.data import IsClient, own_cases
from securedata import crypto

from .models import IRS_STATUSES, ReturnCopy

FILED = (CaseStatus.FILED, CaseStatus.CLOSED)
DOWNLOAD_ROLES = (Role.OWNER, Role.PROCESS, Role.CPA, Role.CALLER, Role.SUPPORT)  # the same people who may open client documents


def can_upload(user, case):
    if user.role in (Role.OWNER, Role.SUPPORT):
        return True
    return user.role == Role.CPA and user.pk in (case.review_cpa_id, case.exec_cpa_id)


def current(case):
    return case.return_copies.select_related('uploaded_by').first()


def info(case, user=None):
    c = current(case)
    out = {'available': bool(c), 'name': c.original_name if c else '', 'size': c.size if c else 0, 'at': c.uploaded_at if c else None,
           'by': (c.uploaded_by.full_name if c and c.uploaded_by else ''), 'version': c.version if c else 0}
    if user is not None:
        out['can_upload'] = case.status in FILED and can_upload(user, case)
    return out


def read(copy):
    data = crypto.decrypt_bytes((store.folder() / f'{copy.blob}.bin').read_bytes())
    if hashlib.sha256(data).hexdigest() != copy.sha256:
        raise crypto.DecryptionError('The stored return copy does not match its fingerprint.')
    return data


def pdf_response(request, case, copy, action, who):
    try:
        data = read(copy)
    except (FileNotFoundError, crypto.DecryptionError):
        audit.record(request, action, 'The filed return copy could not be read', f'{case.case_id} · {case.lead.name}', result='alert')
        raise Http404
    audit.record(request, action, f'{who} downloaded the filed return', f'{case.case_id} · {case.lead.name} · v{copy.version}')
    response = HttpResponse(data, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{copy.original_name}"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'no-store'
    return response


class ReturnCopyView(APIView):
    """GET: is there a copy, and may I upload one. POST (multipart, 'file'): put the filed return on the file."""

    def get(self, request, case_id):
        return Response(info(get_case(request, case_id), request.user))

    @transaction.atomic
    def post(self, request, case_id):
        case = get_case(request, case_id)
        if not can_upload(request.user, case):
            raise PermissionDenied('Only the CPA on this file, Support or the Owner can add the filed return.')
        if case.status not in FILED:
            raise ValidationError('Add the copy once the return is filed.')
        up = request.FILES.get('file')
        if not up:
            raise ValidationError('Choose the PDF of the filed return.')
        if up.size > store.MAX_BYTES:
            raise ValidationError('That file is over 10 MB.')
        if up.size == 0:
            raise ValidationError('That file is empty.')
        data = up.read()
        name = store.clean_name(up.name)
        if not (name.lower().endswith('.pdf') and data.startswith(b'%PDF-')):
            raise ValidationError('Use the PDF of the filed return.')
        blob = uuid.uuid4().hex
        (store.folder() / f'{blob}.bin').write_bytes(crypto.encrypt_bytes(data))
        last = case.return_copies.select_for_update().first()
        version = (last.version if last else 0) + 1
        ReturnCopy.objects.create(case=case, version=version, blob=blob, original_name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest(), uploaded_by=request.user)
        CaseEvent.objects.create(case=case, kind='filing', by=request.user, text=f'Filed return copy added for the client portal ({name}, v{version})')
        audit.record(request, 'return.upload', 'Added the filed return copy', f'{case.case_id} · {case.lead.name} · v{version}')
        return Response(info(case, request.user), status=http.HTTP_201_CREATED)


class ReturnCopyDownloadView(APIView):
    def get(self, request, case_id):
        if request.user.role not in DOWNLOAD_ROLES:
            raise PermissionDenied('Your role can’t open client documents.')
        case = get_case(request, case_id)
        copy = current(case)
        if not copy:
            raise Http404
        return pdf_response(request, case, copy, 'return.download', 'Staff')


def filed_summary(case):
    """What the client sees on a filed or closed return: the summary card and whether the PDF is ready. Only the last four of the SSN."""
    if case.status not in FILED:
        return None
    f = getattr(case, 'filing_record', None)
    p = getattr(case.lead, 'protected', None)
    cpa = case.exec_cpa or case.review_cpa
    c = current(case)
    labels = dict(IRS_STATUSES)
    return {
        'taxpayer': case.lead.name, 'ssn_last4': p.ssn_last4 if p else '', 'file_no': case.file_no or case.case_id, 'tax_year': case.tax_year,
        'return_type': case.return_type, 'filed_at': f.filed_at if f else case.closed_at, 'method': f.method if f else '',
        'fed_status': labels.get(f.fed_status, '') if f else '', 'accepted': bool(f and f.fed_status in ('accepted', 'done')),
        'state_status': labels.get(f.state_status, '') if f and f.state_status else '', 'prepared_by': cpa.full_name if cpa else '',
        'copy': {'available': bool(c), 'at': c.uploaded_at if c else None, 'size': c.size if c else 0},
    }


class ClientReturnCopyView(APIView):
    """The client downloads the filed return of one of their own filed (or closed) cases. Audited."""
    allow_clients = True
    permission_classes = APIView.permission_classes + [IsClient]

    def get(self, request, case_id):
        case = own_cases(request.user).filter(case_id=case_id, status__in=FILED).first()
        copy = current(case) if case else None
        if not copy:
            raise Http404
        return pdf_response(request, case, copy, 'portal.return.download', 'The client')
