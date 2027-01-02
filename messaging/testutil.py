"""For tests: give staff a working mailbox of their own, since client emails now only go from the sender's own address (mailer.py)."""
from unittest import mock

from django.core.mail import get_connection
from django.utils import timezone

from accounts.models import Profile, Role
from securedata import crypto

from . import mailboxes
from .models import AgentMailbox


def give_mailboxes(testcase, *profiles):
    """Every staff member (or just these) gets a verified mailbox; sending goes to Django's test outbox (mail.outbox)."""
    patcher = mock.patch.object(mailboxes, '_connection', side_effect=lambda *a, **k: get_connection('django.core.mail.backends.locmem.EmailBackend'))
    patcher.start()
    testcase.addCleanup(patcher.stop)
    for p in profiles or Profile.objects.exclude(role=Role.CLIENT):
        AgentMailbox.objects.update_or_create(profile=p, defaults={'email': p.email, 'name': p.full_name, 'host': 'smtp.test', 'port': 587,
                                                                  'username': p.email, 'password': crypto.encrypt('app-password'), 'verified_at': timezone.now()})
