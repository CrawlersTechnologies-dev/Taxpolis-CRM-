"""WhatsApp: receiving messages from Meta's Cloud API, and the inbox rules.

Receiving is built to Meta's documented webhook format and is unit-tested with sample payloads. It has not been
run against Meta itself: that needs a Meta business account, a public web address, and the two values
WHATSAPP_APP_SECRET and WHATSAPP_VERIFY_TOKEN in backend/.env. Until they are set the webhook answers "not found".
Sending is not built yet (it needs Meta credentials and the 24-hour reply rules); the channel stays "not connected".
"""
import hashlib
import hmac
import json
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.roleperms import has
from audit import core as audit
from leads.models import Lead, phone_key
from leads.permissions import visible_leads

from .models import ClientMessage, StrayMessage


def configured():
    return bool(settings.WHATSAPP_APP_SECRET and settings.WHATSAPP_VERIFY_TOKEN)


def valid_signature(raw_body, header):
    """Is this body really from Meta? HMAC-SHA256 of the raw bytes with the app secret, sent as "sha256=<hex>"."""
    if not settings.WHATSAPP_APP_SECRET or not header or not header.startswith('sha256='):
        return False
    expected = hmac.new(settings.WHATSAPP_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len('sha256='):])


def valid_verify_token(token):
    return bool(settings.WHATSAPP_VERIFY_TOKEN) and hmac.compare_digest(settings.WHATSAPP_VERIFY_TOKEN, token or '')


def _body_of(message):
    if message.get('type') == 'text':
        return ((message.get('text') or {}).get('body') or '').strip()
    kind = message.get('type') or 'message'
    return f'[{kind} received · open WhatsApp to view it]'


def _when(message):
    try:
        return datetime.fromtimestamp(int(message['timestamp']), tz=dt_timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


@transaction.atomic
def receive(phone, body, name='', external_id=None, at=None, number=''):
    """Save one incoming message: on the matching lead's timeline, or kept apart if the number is unknown.
    Returns 'lead', 'unknown' or 'duplicate'."""
    if external_id and (ClientMessage.objects.filter(external_id=external_id).exists() or StrayMessage.objects.filter(external_id=external_id).exists()):
        return 'duplicate'
    key = phone_key(phone)
    extra = {'at': at} if at else {}
    lead = Lead.objects.filter(phone_key=key).order_by('-last_touch_at').first() if key else None
    if lead:
        ClientMessage.objects.create(lead=lead, channel='whatsapp', direction='in', body=body, delivery='received', seen=False,
                                     external_id=external_id, number=number, **extra)
        return 'lead'
    StrayMessage.objects.create(phone=phone, phone_key=key, profile_name=name[:150], body=body, external_id=external_id, number=number, **extra)
    return 'unknown'


def ingest(payload):
    """Handle one Meta webhook notification. Only incoming messages are used (delivery receipts are ignored)."""
    results = {'lead': 0, 'unknown': 0, 'duplicate': 0}
    for entry in payload.get('entry') or []:
        for change in entry.get('changes') or []:
            if change.get('field') != 'messages':
                continue
            value = change.get('value') or {}
            names = {c.get('wa_id'): (c.get('profile') or {}).get('name', '') for c in value.get('contacts') or []}
            for message in value.get('messages') or []:
                phone, body = str(message.get('from') or ''), _body_of(message)
                if not phone or not body:
                    continue
                results[receive(phone, body, names.get(phone, ''), message.get('id'), _when(message))] += 1
    return results


def parse(raw_body):
    try:
        payload = json.loads(raw_body)
    except ValueError:
        raise ValidationError('Not valid JSON.')
    if not isinstance(payload, dict) or payload.get('object') != 'whatsapp_business_account':
        raise ValidationError('Not a WhatsApp notification.')
    return payload


# ---- the staff inbox ----

def require_inbox(profile):
    if not has(profile, 'mod.support'):
        raise PermissionDenied('Your role can’t open the WhatsApp inbox.')


def link_stray(request, by, key, lead):
    """The staff member says this unknown number belongs to this lead: move its messages onto the lead's timeline."""
    require_inbox(by)
    if not visible_leads(by, Lead.objects.filter(pk=lead.pk)).exists():
        raise PermissionDenied('You can’t open that lead.')
    strays = list(StrayMessage.objects.filter(phone_key=key))
    if not strays:
        raise ValidationError('Those messages are already linked.')
    with transaction.atomic():
        for s in strays:
            ClientMessage.objects.create(lead=lead, channel='whatsapp', direction='in', body=s.body, at=s.at, delivery='received',
                                         seen=s.seen, external_id=s.external_id, number=s.number)
        StrayMessage.objects.filter(pk__in=[s.pk for s in strays]).delete()
    audit.record(request, 'whatsapp.link', 'Linked a WhatsApp number to a lead', f'{lead.lead_id} · {lead.name} · ends {key[-4:]}')
    return len(strays)
