"""Write to the audit log. Call `record()` after something worth remembering happens."""
import hashlib
import json

from django.db import transaction
from django.utils import timezone

from .models import AuditEntry, AuditHead

GENESIS = '0' * 64


def client_ip(request):
    """The caller's IP address. Behind a proxy later, this needs the proxy's
    forwarded-for header, trusted only from that proxy."""
    return (request.META.get('REMOTE_ADDR') or None) if request else None


def digest(prev_hash, fields):
    text = json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256((prev_hash + text).encode('utf-8')).hexdigest()


def fields_of(entry):
    return {
        'at': entry.at.isoformat(), 'user_id': entry.user_id, 'user_label': entry.user_label, 'action': entry.action,
        'event': entry.event, 'record': entry.record, 'result': entry.result, 'ip': entry.ip,
    }


def _who(request, user, label):
    user = user or (getattr(request, 'user', None) if request else None)
    pk = getattr(user, 'pk', None) if getattr(user, 'is_authenticated', False) else None
    if label is None:
        label = (getattr(user, 'full_name', '') or getattr(user, 'email', '')) if pk else ''
    return pk, label


@transaction.atomic
def record(request, action, event, record='', result='ok', user=None, label=None):
    """Add one line to the audit log.

    Pass no secrets: no passwords, codes, tokens or full SSNs. Keep `record`
    to a short description like "L-1003 · Divya Nair".
    """
    user_id, who = _who(request, user, label)
    head, _ = AuditHead.objects.select_for_update().get_or_create(pk=1, defaults={'last_hash': GENESIS})
    entry = AuditEntry(
        at=timezone.now(), user_id=user_id, user_label=(who or '')[:200], action=action[:40], event=event[:200],
        record=(record or '')[:300], result=result, ip=client_ip(request), prev_hash=head.last_hash,
    )
    entry.hash = digest(head.last_hash, fields_of(entry))
    entry.save(force_insert=True)
    head.last_hash = entry.hash
    head.save(update_fields=['last_hash'])
    return entry


def verify(batch=500):
    """Walk the whole chain. Returns (ok, number checked, id of the first entry that doesn't fit)."""
    prev, checked = GENESIS, 0
    for entry in AuditEntry.objects.order_by('id').iterator(chunk_size=batch):
        if entry.prev_hash != prev or entry.hash != digest(prev, fields_of(entry)):
            return False, checked, entry.id
        prev, checked = entry.hash, checked + 1
    head = AuditHead.objects.filter(pk=1).first()
    if head and head.last_hash != prev:
        return False, checked, None  # the newest entry(ies) were removed
    return True, checked, None
