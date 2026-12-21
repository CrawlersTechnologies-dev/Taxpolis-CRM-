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
from django.db.models import Q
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
def create_link(case, by, request=None, days=None):
    """A new link for this case; any earlier one stops working. Returns (link, url): the url is shown once."""
    now = timezone.now()
    replaced = DocLink.objects.filter(case=case, revoked_at__isnull=True, expires_at__gt=now).count()  # a link the client may already have
    DocLink.objects.filter(case=case, revoked_at__isnull=True).update(revoked_at=now)
    link = DocLink(case=case, created_by=by, expires_at=now + timedelta(days=days or LINK_DAYS))
    secret = secrets.token_urlsafe(32)
    link.secret_hash = hash_code(link.id, 'upload:' + secret)
    link.save()
    audit.record(request, 'doclink.create', 'Made a document link' + (' (the earlier link stopped working)' if replaced else ''), f'{case.case_id} · {case.lead.name}')
    if replaced:
        CaseEvent.objects.create(case=case, kind='link', text=f'A new upload link was made; the earlier link stopped working · {by.full_name}', by=by)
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


def check_type(doc, uploaded):
    """The document's field may allow only some file types (for example PDF only)."""
    from cases.services import accepted_types
    ext = (uploaded.name.rsplit('.', 1)[-1] if '.' in uploaded.name else '').upper().replace('JPEG', 'JPG')
    allowed = accepted_types(doc.name)
    if ext in ('PDF', 'JPG', 'PNG') and ext not in allowed:
        raise ValidationError('This document must be a ' + ' or '.join(sorted(allowed)) + ' file.')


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
    if source in ('link', 'portal'):
        from portal.activity import record
        record('upload', doc.case.lead, doc.case, doc.name)
    return doc


def read_file(stored):
    """The plain bytes of a stored file. Raises if the file is missing or has been changed."""
    path = folder() / f'{stored.blob}.bin'
    data = crypto.decrypt_bytes(path.read_bytes())
    if hashlib.sha256(data).hexdigest() != stored.sha256:
        raise crypto.DecryptionError('A stored file does not match its fingerprint.')
    return data


def can_upload(case):
    return case.status in UPLOAD_STATUSES and not case.docs_in_at  # once submitted, the agent is checking


MAX_CLIENT_DOCS = 15


def add_client_document(case, name):
    """The client asks to send one more document (a 1099-B, a receipt...). It never holds up Submit, but it appears for the team to review."""
    if not can_upload(case):
        raise ValidationError('These documents were already submitted. Your agent will contact you if anything else is needed.')
    name = re.sub(r'\s+', ' ', str(name or '')).strip()
    if not name:
        raise ValidationError('Type the name of the document.')
    if len(name) > 60:
        raise ValidationError('Keep the name under 60 characters.')
    if case.docs.filter(added_by_client=True).count() >= MAX_CLIENT_DOCS:
        raise ValidationError(f'You can add up to {MAX_CLIENT_DOCS} extra documents.')
    if case.docs.filter(name__iexact=name).exists():
        raise ValidationError(f'{name} is already on your list.')
    doc = CaseDocument.objects.create(case=case, name=name, status=DocStatus.MISSING, optional=True, added_by_client=True)
    CaseEvent.objects.create(case=case, kind='docs', text=f'Client added a document: {name}', by_client=True, at=timezone.now())
    return doc


def still_needed(case):
    """How many documents the client must still send: missing ones (unless optional) and ones sent back for correction."""
    return case.docs.filter(Q(status=DocStatus.MISSING, optional=False) | Q(status=DocStatus.REJECTED)).count()


def questions_left(case):
    """Required link questions the client hasn't answered yet."""
    return case.questions.filter(required=True, value='').count()


def check_answer(q, raw):
    """The client's answer to one link question, cleaned; '' clears it. Raises ValidationError when it doesn't fit the question."""
    import datetime
    value = ' '.join(str(raw if raw is not None else '').split())
    if not value:
        return ''
    if q.kind == 'text':
        if len(value) > 200:
            raise ValidationError(f'{q.label}: keep it under 200 characters.')
    elif q.kind == 'number':
        value = value.replace(',', '')
        if not re.fullmatch(r'-?\d{1,12}(\.\d{1,2})?', value):
            raise ValidationError(f'{q.label}: enter a number.')
    elif q.kind == 'date':
        try:
            day = datetime.date.fromisoformat(value)
        except ValueError:
            raise ValidationError(f'{q.label}: enter a date.')
        if not 1900 <= day.year <= 2100:
            raise ValidationError(f'{q.label}: enter a date.')
        value = day.isoformat()
    elif q.kind == 'select':
        if value not in q.options:
            raise ValidationError(f'{q.label}: pick one of the choices.')
    return value


def save_answers(case, answers):
    """Save the client's answers ({question id: value}). Only while they can still upload."""
    from django.utils import timezone
    if not can_upload(case):
        raise ValidationError('These documents were already submitted. Your agent will contact you if anything else is needed.')
    if not isinstance(answers, dict) or len(answers) > 50:
        raise ValidationError('Send your answers.')
    by_id = {str(q.pk): q for q in case.questions.all()}
    cleaned = {}
    for key, raw in answers.items():
        q = by_id.get(str(key))
        if not q:
            raise ValidationError('That question is not on your link.')
        cleaned[q] = check_answer(q, raw)  # checks every answer before saving any
    changed = []
    for q, value in cleaned.items():
        if value != q.value:
            q.value, q.answered_at = value, timezone.now() if value else None
            q.save(update_fields=['value', 'answered_at'])
            changed.append(q.label)
    return changed


def submit(case):
    if not can_upload(case):
        raise ValidationError('These documents were already submitted.')
    if questions_left(case):
        raise ValidationError('Please answer every required question first.')
    from questionnaire.services import is_complete
    if not is_complete(case) and not case.details_skip:  # the agent skipped the details with a reason: the team fills them in
        raise ValidationError('Please finish the questionnaire first: every required question needs an answer.')
    if still_needed(case):
        raise ValidationError('Please upload every document first, including any that need to be sent again.')
    return client_submit(case)
