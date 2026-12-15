"""What to do with each call Invytra sends us (the webhook). The signature is checked before this runs.

Events used (https://invytra.com/developers/whatsapp-api):
- whatsapp.message.received: a client wrote to our number. Saved on their timeline (or kept apart if the number is unknown).
  A plain STOP-type word also switches WhatsApp off for that client.
- whatsapp.message.sent: a message our numbers sent. Ones sent from Invytra's own inbox, a campaign or an auto-reply are
  added to the timeline. Ones sent through the API are skipped here: our own sending saves them.
- whatsapp.message.status: delivered, read or failed. A failure is marked on the message so staff can see it.
- lead.unsubscribed: someone replied STOP (or left an email list). With a phone number, WhatsApp is switched off for them.

Events can arrive twice or out of order, so every step is safe to repeat. The answer is always 200 once the call is ours,
because Invytra turns a webhook off after 20 failures in a row.
"""
from django.utils.dateparse import parse_datetime

from audit import core as audit
from leads.models import Lead, phone_key
from telephony.inbound import STOP_WORDS

from . import whatsapp
from .invytra import digits
from .models import ClientMessage

MAX_BODY = 4000


def _data(event):
    data = event.get('data')
    return data if isinstance(data, dict) else {}


def _phone(data):
    contact = data.get('contact') if isinstance(data.get('contact'), dict) else {}
    return digits(data.get('contactPhone') or data.get('phone') or contact.get('phone') or data.get('from'))


def _when(data):
    stamps = data.get('timestamps') if isinstance(data.get('timestamps'), dict) else {}
    value = stamps.get('created') or stamps.get('sent')
    try:
        return parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _body(data):
    text = (data.get('text') or '').strip() if isinstance(data.get('text'), str) else ''
    if text:
        return text[:MAX_BODY]
    kind = data.get('type') or 'message'
    return f'[{kind} received · open WhatsApp to view it]' if data.get('direction') == 'in' else f'[{kind} sent from WhatsApp]'


def _message_id(data):
    return str(data.get('wamid') or data.get('id') or '')[:200] or None


def _lead(phone):
    key = phone_key(phone)
    return Lead.objects.filter(phone_key=key).order_by('-last_touch_at').first() if key else None


def opt_out(request, phone, why):
    """The client said STOP: never message them on WhatsApp again (until they agree again). Returns True if it changed anything."""
    lead = _lead(phone)
    if not lead or not lead.consent_whatsapp:
        return False
    Lead.objects.filter(pk=lead.pk).update(consent_whatsapp=False)
    audit.record(request, 'whatsapp.optout', 'The client asked to stop WhatsApp messages: WhatsApp is switched off for them',
                 f'{lead.lead_id} · {lead.name} · {why}', result='alert')
    return True


def _business_number(data):
    """The business WhatsApp number a message came in on (digits): Invytra's `number` object, else the `to` of an incoming message."""
    n = data.get('number')
    raw = n.get('phone') if isinstance(n, dict) else n or data.get('to')
    return digits(raw)[:20]


def _received(request, data):
    phone = _phone(data)
    if not phone:
        return 'ignored'
    body = _body(dict(data, direction='in'))
    name = (data.get('contact') or {}).get('name', '') if isinstance(data.get('contact'), dict) else ''
    result = whatsapp.receive(phone, body, str(name), _message_id(data), _when(data), number=_business_number(data))
    if result != 'duplicate' and body.strip().lower() in STOP_WORDS:
        opt_out(request, phone, 'replied by WhatsApp')
    return result


def _sent(request, data):
    if str(data.get('source') or '').upper() == 'API':
        return 'ignored'  # our own sending saves these
    external_id = _message_id(data)
    lead = _lead(_phone(data))
    if not lead or not external_id:
        return 'ignored'
    if ClientMessage.objects.filter(external_id=external_id).exists():
        return 'duplicate'
    extra = {'at': _when(data)} if _when(data) else {}
    ClientMessage.objects.create(lead=lead, channel='whatsapp', direction='out', body=_body(dict(data, direction='out')),
                                 template_name=str(data.get('template') or '')[:120], delivery='sent', seen=True,
                                 external_id=external_id, number=_business_number(dict(data, to='')), **extra)
    return 'saved'


def _status(request, data):
    ids = [i for i in {str(data.get('wamid') or ''), str(data.get('id') or '')} if i]
    message = ClientMessage.objects.filter(external_id__in=ids, direction='out').first() if ids else None
    if not message:
        return 'ignored'
    if data.get('status') == 'failed':
        error = data.get('error')
        reason = error.get('message') if isinstance(error, dict) else error
        ClientMessage.objects.filter(pk=message.pk).update(delivery='failed', error=str(reason or 'WhatsApp could not deliver this message.')[:300])
        return 'failed'
    return 'noted'


def _unsubscribed(request, data):
    phone = _phone(data)
    if not phone:
        return 'ignored'  # an email unsubscribe: nothing to do for WhatsApp
    return 'opted_out' if opt_out(request, phone, 'unsubscribed through Invytra') else 'ignored'


HANDLERS = {
    'whatsapp.message.received': _received,
    'whatsapp.message.sent': _sent,
    'whatsapp.message.status': _status,
    'lead.unsubscribed': _unsubscribed,
}


def handle(request, event):
    """Do what this event asks. Returns a short word for tests and logs; unknown events are ignored."""
    handler = HANDLERS.get(event.get('event')) if isinstance(event, dict) else None
    return handler(request, _data(event)) if handler else 'ignored'
