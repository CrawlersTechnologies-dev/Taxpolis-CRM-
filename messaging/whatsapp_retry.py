"""Sending again when Invytra's own server is down (502/503/504 or a Cloudflare 52x): the request never reached WhatsApp.

The retries run in the background, so the person isn't kept waiting. Every try carries the same Idempotency-Key, so a message can
never be sent twice. The message shows "trying again" meanwhile, and "not delivered" if every retry fails. If the server is restarted
while a retry is waiting, run_jobs marks the message not delivered (see give_up_stale)."""
import threading
import time
from datetime import timedelta

from django.db import close_old_connections
from django.utils import timezone

from audit import core as audit

from . import invytra
from .models import ClientMessage

DELAYS = (60, 60, 60)  # seconds before the 1st, 2nd and 3rd retry
WAITING = 'Invytra (our WhatsApp provider) has a server problem. The CRM is trying again by itself (up to 3 times): don’t send it again.'


def server_down(error):
    status = getattr(error, 'status', None)
    return isinstance(status, int) and (status in (502, 503, 504) or 520 <= status <= 527)


def start(message_id, attempt):
    """Run the retries for one saved message in the background. `attempt()` sends it again and returns WhatsApp's id."""
    threading.Thread(target=run, args=(message_id, attempt), daemon=True).start()


def run(message_id, attempt, sleep=time.sleep):
    close_old_connections()
    try:
        error = None
        for delay in DELAYS:
            sleep(delay)
            if not ClientMessage.objects.filter(pk=message_id, delivery='retrying').exists():
                return
            try:
                external_id = attempt()
            except Exception as failed:  # any refusal; only a server problem is worth another try
                error = failed
                if server_down(failed):
                    continue
                break
            ClientMessage.objects.filter(pk=message_id).update(delivery='sent', error='', external_id=external_id or None)
            audit.record(None, 'message.send', 'WhatsApp message sent after retrying', f'message {message_id}', label='System')
            return
        ClientMessage.objects.filter(pk=message_id, delivery='retrying').update(delivery='failed', error=str(getattr(error, 'message', error))[:300])
        audit.record(None, 'message.send', 'Message not delivered after retrying', f'message {message_id}', result='alert', label='System')
    finally:
        close_old_connections()


def give_up_stale():
    """Messages still "trying again" long after the last retry was due (the server restarted): mark them not delivered."""
    return ClientMessage.objects.filter(delivery='retrying', at__lt=timezone.now() - timedelta(minutes=15)) \
        .update(delivery='failed', error='Not sent: Invytra had a server problem. Please send it again.')
