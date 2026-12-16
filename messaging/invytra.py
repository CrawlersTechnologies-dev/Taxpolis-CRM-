"""WhatsApp through Invytra (https://invytra.com/developers/whatsapp-api), using only the standard library.

Only the API key (starts with inv_) and the webhook secret from backend/.env are used; neither is ever sent to the browser.
With no key the WhatsApp channel simply stays "not connected".

This file is the thin layer that talks to Invytra: send a template, a text or a file, look up a contact, list templates,
and check the signature on the calls Invytra sends us. The rules (consent, 24-hour window, approved templates) are
enforced by Invytra and also by our own checks before anything is sent.
"""
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

TOLERANCE_SECONDS = 300
TIMEOUT_SECONDS = 15

# What staff see when Invytra refuses a message, in plain words. The code is Invytra's own.
FRIENDLY = {
    'WINDOW_CLOSED': 'It has been more than 24 hours since this person last wrote, so only an approved template can be sent now.',
    'OPTED_OUT': 'This person asked not to get messages (they replied STOP). Nothing was sent.',
    'NO_CONSENT': 'This person has not agreed to WhatsApp messages yet, so only service updates (not marketing) can be sent.',
    'NUMBER_NOT_CONNECTED': 'The WhatsApp number needs to be reconnected in Invytra.',
    'NUMBER_NOT_FOUND': 'That WhatsApp number is not in the Invytra workspace.',
    'TEMPLATE_NOT_FOUND': 'That template is not in Invytra. Check its name and language.',
    'UNAUTHORIZED': 'Invytra did not accept the API key. Ask the Owner to check it.',
    'PLAN': 'The Invytra plan no longer includes the API.',
    'RATE_LIMITED': 'Too many messages at once. Try again in a moment.',
    'SEND_FAILED': 'WhatsApp refused this message.',
    'NOT_SET_UP': 'WhatsApp is not available on the Invytra side right now.',
}


class InvytraError(Exception):
    """Something Invytra refused or could not do. `code` is Invytra's code (or UNREACHABLE / NOT_CONNECTED)."""

    def __init__(self, message, code='ERROR', retry_after=None, status=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.retry_after = retry_after
        self.status = status  # the HTTP status, when Invytra answered


def configured():
    return bool(settings.INVYTRA_API_KEY)


def digits(phone):
    """Invytra wants the number with country code and digits only (a leading + is fine to remove)."""
    return re.sub(r'\D', '', str(phone or ''))


def _request(method, path, body=None, query=None, idempotency_key=None, whole=False):
    if not configured():
        raise InvytraError('WhatsApp is not connected.', 'NOT_CONNECTED')
    url = settings.INVYTRA_API_URL + path
    if query:
        url += '?' + urllib.parse.urlencode({k: v for k, v in query.items() if v not in (None, '')})
    headers = {'Authorization': f'Bearer {settings.INVYTRA_API_KEY}', 'Accept': 'application/json', 'User-Agent': 'crm-backend/1.0'}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    if idempotency_key:
        headers['Idempotency-Key'] = str(idempotency_key)[:100]
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
            payload = json.loads(res.read() or b'{}')
    except urllib.error.HTTPError as err:
        raise _refusal(err)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        raise InvytraError('Could not reach WhatsApp. Try again in a moment.', 'UNREACHABLE')
    if whole:
        return payload
    return payload.get('data', payload) if isinstance(payload, dict) else payload


def _refusal(err):
    """Turn an HTTP error from Invytra into an InvytraError with a plain message.

    Invytra's reason may come as {"error": {"code", "message"}}, {"error": "text"}, {"message": "text"} or plain text: read all of them,
    so the real reason is shown and never thrown away."""
    raw = ''
    try:
        raw = (err.read() or b'').decode('utf-8', 'replace')
    except (AttributeError, OSError):
        pass
    is_json = True
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        body, is_json = {}, False
    body = body if isinstance(body, dict) else {}
    info = body.get('error')
    if isinstance(info, str):
        info = {'message': info}
    info = info if isinstance(info, dict) else {}
    code = str(info.get('code') or body.get('code') or ('RATE_LIMITED' if err.code == 429 else 'UNAUTHORIZED' if err.code == 401 else 'ERROR'))
    said = str(info.get('message') or body.get('message') or body.get('detail') or '').strip()
    if not said and raw and not is_json:
        said = raw.strip()[:160]  # not JSON: show what Invytra wrote
    # A refused send carries Meta's own reason and code, e.g. "... (Meta error 131042)": never replace it with our general sentence.
    message = (said if code == 'SEND_FAILED' and said else FRIENDLY.get(code)) or said or f'WhatsApp refused this message (error {err.code}).'
    # Invytra's own server (or the gateway in front of it) is down: say that plainly, not the gateway's technical text.
    if 'cloudflare' in raw.lower() or (code == 'ERROR' and (err.code in (502, 503, 504) or 520 <= err.code <= 527)):
        message = f'Invytra (our WhatsApp provider) has a server problem right now (error {err.code}). Wait a few minutes and check the chat before sending again.'
    try:
        retry_after = int(err.headers.get('Retry-After')) if err.headers and err.headers.get('Retry-After') else None
    except (TypeError, ValueError):
        retry_after = None
    return InvytraError(message, code, retry_after, status=err.code)


def _base(to, from_number=None):
    body = {'to': digits(to)}
    sender = digits(from_number or settings.INVYTRA_NUMBER)
    if sender:
        body['from'] = sender
    return body


def send_template(to, name, language='en', variables=None, header_media_url=None, first_name='', opt_in=None,
                  from_number=None, idempotency_key=None):
    """Send an approved template. Works any time (the only way to start a chat or write after 24 hours)."""
    template = {'name': name, 'language': language, 'variables': {str(k): str(v) for k, v in (variables or {}).items()}}
    if header_media_url:
        template['headerMediaUrl'] = header_media_url
    body = dict(_base(to, from_number), type='template', template=template)
    contact = {}
    if first_name:
        contact['firstName'] = first_name
    if opt_in is True:
        contact['optIn'] = True
    if contact:
        body['contact'] = contact
    return _request('POST', '/whatsapp/messages', body, idempotency_key=idempotency_key)


def send_text(to, text, reply_to=None, from_number=None, idempotency_key=None):
    """Free-form text. Only inside the 24-hour window after the person's last message."""
    body = dict(_base(to, from_number), type='text', text=text)
    if reply_to:
        body['replyTo'] = reply_to
    return _request('POST', '/whatsapp/messages', body, idempotency_key=idempotency_key)


def send_file(to, url, kind='document', file_name='', caption='', from_number=None, idempotency_key=None):
    """A file (image, video, audio or document) from a public https address. Only inside the 24-hour window."""
    media = {'type': kind, 'url': url}
    if file_name:
        media['fileName'] = file_name
    if caption:
        media['caption'] = caption
    body = dict(_base(to, from_number), type='media', media=media)
    return _request('POST', '/whatsapp/messages', body, idempotency_key=idempotency_key)


def contact_state(phone):
    """Has this person opted out, and until when may we send free text (windowOpenUntil, None = template only)?"""
    return _request('GET', f'/whatsapp/contacts/{digits(phone)}')


def numbers():
    """The workspace's WhatsApp business numbers: [{id, phone, displayPhone, name, status, quality, messagingTier}, ...]."""
    return _request('GET', '/whatsapp/numbers') or []


def templates(status='approved'):
    """The workspace's templates, so our approval flag can follow Meta's."""
    return _request('GET', '/whatsapp/templates', query={'status': status})


def messages(since=None, direction=None, before=None, limit=100):
    """Chat history, newest first: {'data': [message, ...], 'nextBefore': id or None}. Used to catch up on what the webhook didn't deliver."""
    return _request('GET', '/whatsapp/messages', query={'since': since, 'direction': direction, 'before': before, 'limit': limit}, whole=True)


def message(message_id):
    """One message by Invytra id or Meta wamid: use it to check a status we missed."""
    return _request('GET', f'/whatsapp/messages/{urllib.parse.quote(str(message_id), safe="")}')


def verify_signature(raw_body, header, secret=None, now=None):
    """True when `header` (the Invytra-Signature value, "t=<unix time>,v1=<hex>") matches the raw request body and is recent."""
    secret = settings.INVYTRA_WEBHOOK_SECRET if secret is None else secret
    if not secret or not header:
        return False
    try:
        parts = dict(p.split('=', 1) for p in header.split(','))
        stamp, signature = parts['t'], parts['v1']
        age = abs((now or time.time()) - int(stamp))
    except (KeyError, ValueError):
        return False
    if age > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), stamp.encode() + b'.' + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
