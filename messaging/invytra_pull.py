"""Catching up on incoming WhatsApp messages by asking Invytra, instead of waiting for it to call us.

The webhook is the fast, normal way (see invytra_events). This is the other way round: we ask "what did people write since
last time?". It works with no public web address (a laptop), and it is the safety net if the webhook was down or missed one.

Only incoming messages are pulled. Each goes through the same code as the webhook, so a message is never saved twice,
unknown numbers go to the "unknown numbers" list, and a STOP reply still switches WhatsApp off for that client.
"""
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Max
from django.utils import timezone

from audit import core as audit

from . import invytra, invytra_events
from .models import ClientMessage, StrayMessage

LOOK_BACK = timedelta(days=7)   # never ask for more than a week of history
OVERLAP = timedelta(hours=1)    # start a little before the last message we have, in case of a gap
MIN_GAP_SECONDS = 15            # screens ask often; Invytra is asked at most this often
MAX_PAGES = 10                  # 100 messages a page
LOCK_KEY = 'invytra:pull-lock'


def starting_point(now=None):
    """Ask Invytra for messages since a little before the newest incoming WhatsApp message we already have."""
    now = now or timezone.now()
    newest = [ClientMessage.objects.filter(channel='whatsapp', direction='in').aggregate(t=Max('at'))['t'],
              StrayMessage.objects.aggregate(t=Max('at'))['t']]
    newest = [t for t in newest if t]
    start = (max(newest) - OVERLAP) if newest else now - LOOK_BACK
    return max(start, now - LOOK_BACK)


def pull(request=None, force=False):
    """Fetch incoming messages we don't have yet. Returns {'checked', 'new', 'unknown', 'skipped'}.
    Raises InvytraError if Invytra can't be asked (the caller shows its plain message)."""
    result = {'checked': 0, 'new': 0, 'unknown': 0, 'skipped': False}
    if not invytra.configured():
        result['skipped'] = True
        return result
    if not force and not cache.add(LOCK_KEY, 1, MIN_GAP_SECONDS):
        result['skipped'] = True  # someone asked a moment ago
        return result
    since = starting_point().isoformat()
    found, before = [], None
    for _ in range(MAX_PAGES):
        page = invytra.messages(since=since, direction='in', before=before) or {}
        found += page.get('data') or []
        before = page.get('nextBefore')
        if not before:
            break
    for message in reversed(found):  # oldest first
        outcome = invytra_events.handle(request, {'event': 'whatsapp.message.received', 'data': message})
        result['checked'] += 1
        result['new'] += outcome in ('lead', 'unknown')
        result['unknown'] += outcome == 'unknown'
    if result['new']:
        audit.record(request, 'whatsapp.pull', 'Fetched new WhatsApp messages from Invytra', f"{result['new']} new · {result['unknown']} from unknown numbers")
    return result
