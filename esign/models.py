from django.db import models
from django.utils import timezone

from accounts.models import Profile

CONTACT_CHANNELS = ['Phone call', 'WhatsApp', 'Email']
RECEIVED_VIA = ['Email', 'WhatsApp', 'In person', 'Client portal']
UNLOCK_HOW = ['Call to registered mobile', 'Video call', 'Email from registered address', 'In person']
MAX_WRONG_NAMES = 5


class SignatureRequest(models.Model):
    """The client's signature on Form 8879 for one case: sent by the CPA, signed, then verified by Support.

    The signature itself is recorded by Support once the client has returned it (the client portal will let
    clients sign directly in a later phase).
    """

    class Status(models.TextChoices):
        SENT = 'sent', 'Waiting for the client'
        SIGNED = 'signed', 'Signed · to verify'
        VERIFIED = 'verified', 'Verified'

    case = models.OneToOneField('cases.Case', on_delete=models.CASCADE, related_name='signature')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SENT, db_index=True)
    work_summary = models.TextField(blank=True)
    sent_at = models.DateTimeField(default=timezone.now)
    sent_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_name = models.CharField(max_length=150, blank=True)
    received_via = models.CharField(max_length=20, blank=True)
    recorded_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    wrong_names = models.PositiveSmallIntegerField(default=0)  # wrong typed names in the portal since the last unlock
    locked_at = models.DateTimeField(null=True, blank=True)  # signing in the portal is paused until Support or the Owner unlocks it
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


class SignatureContact(models.Model):
    """One time Support got in touch with the client about signing."""

    request = models.ForeignKey(SignatureRequest, on_delete=models.CASCADE, related_name='contacts')
    channel = models.CharField(max_length=20)
    note = models.CharField(max_length=300)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-at', '-id']
