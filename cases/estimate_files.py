"""Files the CPA attaches to the estimate (a PDF of their workings, a letter, a scan) so Billing can send them to the client with it.

Kept like client documents: checked to be a real PDF, JPG or PNG, encrypted on disk under a random name, and every download is
written to the audit log. The CPA on the file (or the Owner) adds and removes them while the estimate is being worked on; Billing,
Support and the Owner can open them; Billing attaches them to the estimate email.
"""
import hashlib
import uuid

from django.http import Http404, HttpResponse
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from doclinks import services as store
from securedata import crypto

from .models import CaseEvent, CaseStatus, EstimateFile

KINDS = {'.pdf': (b'%PDF-', 'application/pdf'), '.jpg': (b'\xff\xd8\xff', 'image/jpeg'), '.jpeg': (b'\xff\xd8\xff', 'image/jpeg'),
         '.png': (b'\x89PNG\r\n\x1a\n', 'image/png')}
OPEN = (CaseStatus.CPA_REVIEW, CaseStatus.BILLING, CaseStatus.INVOICED)  # while the estimate is being worked on and sent
MAX_FILES = 5
VIEW_ROLES = (Role.OWNER, Role.CPA, Role.BILLING, Role.SUPPORT)


def can_add(user, case):
    if case.status not in OPEN:
        return False
    if user.role == Role.OWNER:
        return True
    return user.role == Role.CPA and (user.pk in (case.review_cpa_id, case.exec_cpa_id) or case.review_cpa_id is None)


def file_json(f):
    return {'id': f.pk, 'name': f.original_name, 'size': f.size, 'mime': f.mime, 'at': f.uploaded_at, 'by': f.uploaded_by.full_name if f.uploaded_by else ''}


def listing(case, user):
    if user.role not in VIEW_ROLES:
        return None
    return {'files': [file_json(f) for f in case.estimate_files.all()], 'can_add': can_add(user, case)}  # prefetched in the case list


def read(f):
    data = crypto.decrypt_bytes((store.folder() / f'{f.blob}.bin').read_bytes())
    if hashlib.sha256(data).hexdigest() != f.sha256:
        raise crypto.DecryptionError('The stored file does not match its fingerprint.')
    return data


def attachments(case):
    """(name, bytes, type) for every estimate file, for the email. A file that can't be read is left out (and logged by the caller)."""
    out = []
    for f in case.estimate_files.all():
        try:
            out.append((f.original_name, read(f), f.mime))
        except (FileNotFoundError, crypto.DecryptionError):
            continue
    return out


class EstimateFilesView(APIView):
    """GET: the estimate's files. POST (multipart 'file'): the CPA adds one."""
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request, case_id):
        from .views import get_case
        data = listing(get_case(request, case_id), request.user)
        if data is None:
            raise PermissionDenied('Your role can’t open the estimate files.')
        return Response(data)

    def post(self, request, case_id):
        from .views import get_case
        case = get_case(request, case_id)
        if not can_add(request.user, case):
            raise PermissionDenied('Only the CPA on this file (or the Owner) can add files to the estimate, while it is with the CPA or Billing.')
        if case.estimate_files.count() >= MAX_FILES:
            raise ValidationError(f'Up to {MAX_FILES} files. Remove one first.')
        up = request.FILES.get('file')
        if not up:
            raise ValidationError('Choose a PDF, JPG or PNG.')
        if up.size > store.MAX_BYTES:
            raise ValidationError('That file is over 10 MB.')
        if up.size == 0:
            raise ValidationError('That file is empty.')
        data = up.read()
        name = store.clean_name(up.name)
        ext = '.' + name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        magic, mime = KINDS.get(ext, (None, None))
        if not magic or not data.startswith(magic):
            raise ValidationError('Use a PDF, JPG or PNG file.')
        blob = uuid.uuid4().hex
        (store.folder() / f'{blob}.bin').write_bytes(crypto.encrypt_bytes(data))
        f = EstimateFile.objects.create(case=case, blob=blob, original_name=name, mime=mime, size=len(data), sha256=hashlib.sha256(data).hexdigest(), uploaded_by=request.user)
        CaseEvent.objects.create(case=case, kind='estimate', by=request.user, text=f'File added to the estimate: {name}')
        audit.record(request, 'estimate.file_add', 'Added a file to the estimate', f'{case.case_id} · {name}')
        return Response(file_json(f), status=http.HTTP_201_CREATED)


class EstimateFileView(APIView):
    """GET: download one file (Owner, CPA, Billing, Support). DELETE: the CPA or Owner removes it."""

    def _file(self, request, case_id, file_id):
        from .views import get_case
        case = get_case(request, case_id)
        f = case.estimate_files.filter(pk=file_id).first()
        if not f:
            raise Http404
        return case, f

    def get(self, request, case_id, file_id):
        if request.user.role not in VIEW_ROLES:
            raise PermissionDenied('Your role can’t open the estimate files.')
        case, f = self._file(request, case_id, file_id)
        try:
            data = read(f)
        except (FileNotFoundError, crypto.DecryptionError):
            audit.record(request, 'estimate.file_open', 'An estimate file could not be read', f'{case.case_id} · {f.original_name}', result='alert')
            raise Http404
        audit.record(request, 'estimate.file_open', 'Opened an estimate file', f'{case.case_id} · {f.original_name}')
        response = HttpResponse(data, content_type=f.mime)
        response['Content-Disposition'] = f'attachment; filename="{f.original_name}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'no-store'
        return response

    def delete(self, request, case_id, file_id):
        case, f = self._file(request, case_id, file_id)
        if not can_add(request.user, case):
            raise PermissionDenied('Only the CPA on this file (or the Owner) can remove estimate files.')
        name = f.original_name
        try:
            (store.folder() / f'{f.blob}.bin').unlink(missing_ok=True)
        except OSError:
            pass
        f.delete()
        CaseEvent.objects.create(case=case, kind='estimate', by=request.user, text=f'File removed from the estimate: {name}')
        audit.record(request, 'estimate.file_remove', 'Removed a file from the estimate', f'{case.case_id} · {name}')
        return Response(listing(case, request.user))
