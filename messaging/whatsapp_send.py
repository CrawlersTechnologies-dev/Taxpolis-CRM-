"""Sending one WhatsApp message to a client through Invytra, with WhatsApp's own rules applied first.

- A template message: our template's words must match a template Meta has approved (found in Invytra), and nothing in the
  fixed words may have been changed. The values of the {{placeholders}} are taken out of the finished message and sent as
  Invytra's {{1}}, {{2}}... in the order they appear.
- A free-form message: only inside the 24 hours after the client last wrote (Invytra tells us), and never to someone who opted out.

Consent, roles, the "no SSN" scan and the audit entry are handled by conversations.send before this runs.
"""
import re
import uuid

from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from telephony import provider

from . import invytra
from .invytra import InvytraError

_TOKEN = re.compile(r'\{\{\s*(\w+)\s*\}\}')
CACHE_KEY, CACHE_SECONDS = 'invytra:approved-templates', 300


def _tidy(text):
    return ' '.join((text or '').split())


def _shape(body):
    """Our {{first_name}}-style words with each placeholder numbered {{1}}, {{2}}... in order, like Meta's template text."""
    count = 0

    def number(_):
        nonlocal count
        count += 1
        return '{{%d}}' % count
    return _tidy(_TOKEN.sub(number, body or ''))


def approved_templates(refresh=False):
    """Meta-approved templates in Invytra (kept for 5 minutes so a busy desk doesn't ask every time)."""
    found = None if refresh else cache.get(CACHE_KEY)
    if found is None:
        found = invytra.templates('approved') or []
        cache.set(CACHE_KEY, found, CACHE_SECONDS)
    return found


def find_template(body):
    """The approved Invytra template whose words are this body (placeholders counted as {{n}}), or None."""
    shaped = _shape(body)
    return next((t for t in approved_templates() if _tidy(t.get('body')) == shaped), None)


def values_from(template_body, finished_body):
    """The values that were put in for each placeholder, in order, or None when the fixed words were changed."""
    pieces = _TOKEN.split(_tidy(template_body))  # text, name, text, name, ... text
    pattern = ''.join(re.escape(p) if i % 2 == 0 else '(.*?)' for i, p in enumerate(pieces))
    match = re.fullmatch(pattern, _tidy(finished_body), flags=re.DOTALL)
    return [v.strip() for v in match.groups()] if match else None


def _number(phone):
    e164 = provider.e164(phone)
    if not e164:
        raise InvytraError('That phone number can’t be used for WhatsApp. Check it has the country code.', 'INVALID')
    return e164


def _check_window(phone):
    """Free text is allowed only while WhatsApp's 24-hour window is open and the person hasn't opted out."""
    try:
        state = invytra.contact_state(phone) or {}
    except InvytraError as err:
        if err.code == 'NOT_FOUND':  # Invytra has never heard from this number, so no window can be open
            raise InvytraError('This person hasn’t written to our WhatsApp number yet, so only an approved template can be sent. '
                               'Ask them to send us a message first.', 'WINDOW_CLOSED')
        raise
    if state.get('optedOut'):
        raise InvytraError(invytra.FRIENDLY['OPTED_OUT'], 'OPTED_OUT')
    until = parse_datetime(state['windowOpenUntil']) if isinstance(state.get('windowOpenUntil'), str) else None
    if not until or until <= timezone.now():
        raise InvytraError(invytra.FRIENDLY['WINDOW_CLOSED'] + ' Pick an approved template.', 'WINDOW_CLOSED')


def deliver(lead, body, template=None, to='main', from_number=None, key=None):
    """Send to the main number, the alternate one or both. Returns the first WhatsApp message id (kept to match delivery updates).
    Raises InvytraError with a plain message when it can't be sent."""
    numbers = [n for n in {'main': [lead.phone], 'alt': [lead.alt_phone], 'both': [lead.phone, lead.alt_phone]}[to] if n]
    if not numbers:
        raise InvytraError('There is no phone number to send to.', 'INVALID')
    first_name = (lead.name.split() or [''])[0]
    sending = {}
    if template:
        found = find_template(template.body)
        if not found:
            raise InvytraError('This template isn’t approved in WhatsApp yet. It can be sent after Meta approves exactly these words.', 'TEMPLATE_NOT_FOUND')
        if found.get('headerMedia'):
            raise InvytraError('Templates with a file in the header can’t be sent from here yet.', 'UNSUPPORTED')
        values = values_from(template.body, body)
        if values is None:
            raise InvytraError('A WhatsApp template can’t be edited: the words must stay as Meta approved them.', 'TEMPLATE_CHANGED')
        if not all(values):
            raise InvytraError('Fill in every placeholder before sending.', 'INVALID')
        sending = {'name': found['name'], 'language': found.get('language') or 'en', 'variables': {str(i + 1): v for i, v in enumerate(values)}}
    ids = []
    key = key or f'tp-{uuid.uuid4().hex}'  # one per message: a retry reuses it, so nothing is ever sent twice
    for n, phone in enumerate(numbers):
        to_number = _number(phone)
        if sending:
            result = invytra.send_template(to_number, sending['name'], sending['language'], sending['variables'], first_name=first_name,
                                           opt_in=True, from_number=from_number, idempotency_key=f'{key}-{n}')
        else:
            _check_window(to_number)
            result = invytra.send_text(to_number, body, from_number=from_number, idempotency_key=f'{key}-{n}')
        ids.append(str((result or {}).get('wamid') or (result or {}).get('id') or ''))
    return ids[0] or None
