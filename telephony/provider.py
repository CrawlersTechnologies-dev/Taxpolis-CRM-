"""The one place that talks to the phone provider (Twilio): text messages today, calls next.

TWILIO_MODE in backend/.env chooses what happens:
  off   nothing is connected (the default); SMS stays "not connected".
  fake  a simulator. Nothing leaves this computer and nothing costs money; every text is only recorded.
  live  real Twilio, using the account keys in .env (an API key, never the account's main password or token).

The rest of the app only calls the functions here, so switching fake to live changes one setting."""
import base64
import json
import re
import uuid
from urllib import error, parse, request

from django.conf import settings

MODES = ('off', 'fake', 'live')
API = 'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json'


class ProviderError(Exception):
    """The provider refused or could not be reached. The message is safe to show staff (it never holds a key)."""


def mode():
    value = (getattr(settings, 'TWILIO_MODE', '') or 'off').strip().lower()
    return value if value in MODES else 'off'


def _keys():
    return (settings.TWILIO_ACCOUNT_SID, settings.TWILIO_API_KEY_SID, settings.TWILIO_API_KEY_SECRET, settings.TWILIO_PHONE_NUMBER)


def missing():
    """Names of the .env settings that live mode still needs (empty in fake and off modes, or when all are filled in)."""
    if mode() != 'live':
        return []
    names = ('TWILIO_ACCOUNT_SID', 'TWILIO_API_KEY_SID', 'TWILIO_API_KEY_SECRET', 'TWILIO_PHONE_NUMBER')
    return [n for n, v in zip(names, _keys()) if not v]


def ready():
    """Can texts be sent (really or simulated) right now?"""
    return mode() == 'fake' or (mode() == 'live' and not missing())


def status():
    """What the screens show. Never includes a key or secret."""
    m = mode()
    return {
        'mode': m, 'ready': ready(), 'simulated': m == 'fake', 'softphone': m == 'fake',
        'name': {'off': 'Not connected', 'fake': 'Twilio (simulator)', 'live': 'Twilio'}[m],
        'number': settings.TWILIO_PHONE_NUMBER if m == 'live' else ('+1 555 010 0000' if m == 'fake' else ''),
        'missing': missing(),
    }


def e164(phone):
    """+14155550123 from what staff typed. A 10-digit number is taken as US; 11 digits starting 1 is US; otherwise the digits as given.
    Returns '' when it can't be a phone number."""
    digits = re.sub(r'\D', '', phone or '')
    if len(digits) == 10:
        digits = '1' + digits
    if not 11 <= len(digits) <= 15:
        return ''
    return '+' + digits


def start_call(to):
    """Place a call. Fake mode only pretends (the browser shows the ringing). Real calls through the browser need the Twilio voice
    set-up, which comes with the live step; until then live mode says so plainly."""
    if not e164(to):
        raise ProviderError('That is not a valid phone number.')
    if mode() == 'fake':
        return {'sid': 'CAfake' + uuid.uuid4().hex[:26], 'simulated': True}
    raise ProviderError('Calling from the browser is not connected yet. Use your own phone for now.')


def call_control(call, action, digits=''):
    """Hold, resume or send keypad tones on a live call. Fake mode only pretends. Real calls need the Twilio voice set-up (the live step),
    so until then this says so plainly, like start_call."""
    if call.simulated or mode() == 'fake':
        return
    raise ProviderError('Hold and keypad work once Twilio calling is connected.')


def send_sms(to, body):
    """Send one text. Returns {'sid': provider id, 'simulated': bool}. Raises ProviderError with a plain message."""
    number = e164(to)
    if not number:
        raise ProviderError('That is not a valid phone number.')
    body = (body or '').strip()
    if not body:
        raise ProviderError('The message is empty.')
    if len(body) > 1600:
        raise ProviderError('The message is too long for a text (1,600 characters at most).')
    m = mode()
    if m == 'fake':
        return {'sid': 'SMfake' + uuid.uuid4().hex[:26], 'simulated': True}
    if m != 'live' or missing():
        raise ProviderError('Text messages are not connected.')
    account, key, secret, sender = _keys()
    data = parse.urlencode({'To': number, 'From': sender, 'Body': body}).encode()
    req = request.Request(API.format(sid=account), data=data, method='POST')
    req.add_header('Authorization', 'Basic ' + base64.b64encode(f'{key}:{secret}'.encode()).decode())
    try:
        with request.urlopen(req, timeout=15) as resp:  # noqa: S310 (fixed https address)
            sid = json.loads(resp.read().decode()).get('sid', '')
    except error.HTTPError as err:  # Twilio answered with a refusal; its message is plain English
        try:
            detail = json.loads(err.read().decode()).get('message', '')
        except Exception:
            detail = ''
        raise ProviderError((detail or f'The phone provider refused the message (error {err.code}).')[:300])
    except Exception:
        raise ProviderError('The phone provider could not be reached. Try again in a moment.')
    return {'sid': sid, 'simulated': False}
