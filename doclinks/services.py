"""Document links and the encrypted file store.

A link is `<id>.<secret>`; the secret is random and only its keyed hash is stored, so a database copy cannot be used to
upload as a client. Files are checked by their first bytes (not just their name), size-limited, and written to disk
encrypted with the same key as the other protected data."""
import hashlib
import re
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from audit import core as audit
from cases.models import Case, CaseDocument, CaseEvent, CaseStatus, DocStatus
from cases.services import client_submit
from securedata import crypto
from signin.codes import hash_code

from .models import DocLink, StoredFile

LINK_DAYS = 14
MAX_BYTES = 10 * 1024 * 1024
UPLOAD_STATUSES = (CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION)
# (extension, content type, the bytes a real file of that kind starts with)
KINDS = [('pdf', 'application/pdf', (b'%PDF-',)), ('jpg', 'image/jpeg', (b'\xff\xd8\xff',)), ('jpeg', 'image/jpeg', (b'\xff\xd8\xff',)),
         ('png', 'image/png', (b'\x89PNG\r\n\x1a\n',))]


class LinkInvalid(Exception):
    """The link is unknown, wrong, revoked or expired. The message is safe to show."""

    def __init__(self, message='This link is not valid or has expired. Ask your agent for a new one.', http_status=404):
        super().__init__(message)
        self.http_status = http_status


def url_for(link, secret):
    return f'{settings.PORTAL_URL}/?upload={link.id}.{secret}'


@transaction.atomic
def create_link(case, by, request=None):
    """A new link for this case; any earlier one stops working. Returns (link, url): the url is shown once."""
    now = timezone.now()
    DocLink.objects.filter(case=case, revoked_at__isnull=True).update(revoked_at=now)
    link = DocLink(case=case, created_by=by, expires_at=now + timedelta(days=LINK_DAYS))
    secret = secrets.token_urlsafe(32)
    link.secret_hash = hash_code(link.id, 'upload:' + secret)
    link.save()
    audit.record(request, 'doclink.create', 'Made a document link', f'{case.case_id} · {case.lead.name}')
    return link, url_for(link, secret)


def revoke(case, request=None):
    n = DocLink.objects.filter(case=case, revoked_at__isnull=True).update(revoked_at=timezone.now())
    if n:
        audit.record(request, 'doclink.revoke', 'Turned off a document link', f'{case.case_id} · {case.lead.name}')
    return n


def current(case):
    return DocLink.objects.filter(case=case).first()


def resolve(token):
    """The live link for a `<id>.<secret>` token, or LinkInvalid."""
    cid, _, secret = (token or '').partition('.')
    try:
        link = DocLink.objects.select_related('case__lead').filter(pk=uuid.UUID(cid)).first()
    except ValueError:
        link = None
    if not link or not secret:
        raise LinkInvalid()
    import hmac
    if not hmac.compare_digest(hash_code(link.id, 'upload:' + secret), link.secret_hash):
        raise LinkInvalid()
    if link.revoked_at:
        raise LinkInvalid('This link was replaced. Ask your agent for the newest one.', 410)
    if link.expires_at <= timezone.now():
        raise LinkInvalid('This link has expired. Ask your agent for a new one.', 410)
    return link


def touch(link):
    now = timezone.now()
    DocLink.objects.filter(pk=link.pk).update(opens=link.opens + 1, last_opened_at=now, first_opened_at=link.first_opened_at or now)


# ---- files ----

def clean_name(name):
    base = re.split(r'[\\/]', name or 'file')[-1]
    base = re.sub(r'[^\w.\- ()]', '_', base).strip(' .') or 'file'
    return base[-120:]


def sniff(name, data):
    """The content type, if the name and the first bytes agree this is a PDF, JPEG or PNG."""
    ext = (name.rsplit('.', 1)[-1] if '.' in name else '').lower()
    for e, ctype, magics in KINDS:
        if e == ext:
            if any(data.startswith(m) for m in magics):
                return ctype
            break
    raise ValidationError('Use a real PDF, JPG or PNG file.')


def folder():
    path = Path(settings.PRIVATE_FILES_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


@transaction.atomic
def save_file(doc, uploaded, source, by=None, via='Document link', request=None):
    """Store one uploaded version of a document, encrypted, and mark the document uploaded."""
    if uploaded.size > MAX_BYTES:
        raise ValidationError('That file is over 10 MB.')
    if uploaded.size == 0:
        raise ValidationError('That file is empty.')
    data = uploaded.read()
    name = clean_name(uploaded.name)
    ctype = sniff(name, data)
    doc = CaseDocument.objects.select_for_update().get(pk=doc.pk)
    blob = uuid.uuid4().hex
    (folder() / f'{blob}.bin').write_bytes(crypto.encrypt_bytes(data))
    version = doc.version + 1
    StoredFile.objects.create(document=doc, version=version, blob=blob, original_name=name, content_type=ctype, size=len(data),
                              sha256=hashlib.sha256(data).hexdigest(), source=source, uploaded_by=by)
    doc.file, doc.version, doc.status, doc.uploaded_at, doc.via, doc.remark = name, version, DocStatus.UPLOADED, timezone.now(), via, ''
    doc.save(update_fields=['file', 'version', 'status', 'uploaded_at', 'via', 'remark'])
    CaseEvent.objects.create(case=doc.case, kind='docs', text=f'{doc.name} uploaded (v{version})', by=by, by_client=source == 'link')
    return doc


def read_file(stored):
    """The plain bytes of a stored file. Raises if the file is missing or has been changed."""
    path = folder() / f'{stored.blob}.bin'
    data = crypto.decrypt_bytes(path.read_bytes())
    if hashlib.sha256(data).hexdigest() != stored.sha256:
        raise crypto.DecryptionError('A stored file does not match its fingerprint.')
    return data


def can_upload(case):
    return case.status in UPLOAD_STATUSES


def submit(case):
    if not can_upload(case):
        raise ValidationError('These documents were already submitted.')
    if case.docs.filter(status__in=[DocStatus.MISSING, DocStatus.REJECTED]).exists():
        raise ValidationError('Please upload every document first, including any that need to be sent again.')
    return client_submit(case)
