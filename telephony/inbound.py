"""A text from a client arriving (from Twilio's webhook later, or the simulator today).

Finds the client by phone number, saves the message on their timeline, and obeys STOP and START:
STOP-type words switch SMS off for that client (we never text them again); START-type words switch it back on."""
import re

from audit import core as audit
from leads.models import Lead, phone_key
from messaging import conversations

from . import consent
from .models import TextConsent

STOP_WORDS = {'stop', 'stopall', 'unsubscribe', 'cancel', 'end', 'quit'}
START_WORDS = {'start', 'unstop'}


def _word(body):
    return re.sub(r'[^a-z]', '', (body or '').strip().lower())


def lead_for(phone):
    key = phone_key(phone)
    if len(key) != 10:
        return None
    return Lead.objects.filter(phone_key=key).first() or Lead.objects.filter(alt_phone_key=key).first()


def receive(phone, body, request=None):
    """Returns (result, lead): result is 'saved', 'opted_out', 'opted_in' or 'unknown number'."""
    body = (body or '').strip()
    lead = lead_for(phone)
    if not lead or not body:
        return 'unknown number', None
    conversations.record_inbound(lead, 'sms', body)
    word = _word(body)
    result = 'saved'
    if word in STOP_WORDS and lead.consent_sms:
        consent.record(lead, False, TextConsent.Source.SMS_REPLY, request, with_wording=False)
        result = 'opted_out'
    elif word in START_WORDS and not lead.consent_sms:
        consent.record(lead, True, TextConsent.Source.SMS_REPLY, request, with_wording=False)
        result = 'opted_in'
    if result != 'saved':
        audit.record(request, 'sms.optout' if result == 'opted_out' else 'sms.optin',
                     'The client replied STOP: texts are switched off' if result == 'opted_out' else 'The client replied START: texts are switched on',
                     f'{lead.lead_id} · {lead.name}', result='alert' if result == 'opted_out' else 'ok')
    return result, lead
