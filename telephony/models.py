import uuid

from django.db import models
from django.utils import timezone

from accounts.models import Profile


class TelCall(models.Model):
    """One call placed from the in-browser phone. The number is never stored in full (last 4 digits only); the lead says who was called.
    Times come from the server, so the length of a call can't be typed in or changed by the browser."""

    class Status(models.TextChoices):
        RINGING = 'ringing', 'Ringing'
        CONNECTED = 'connected', 'Connected'
        ENDED = 'ended', 'Ended'
        NO_ANSWER = 'no_answer', 'No answer'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lead = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='tel_calls')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    which = models.CharField(max_length=4, default='main')  # main or alt number
    last4 = models.CharField(max_length=4, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RINGING, db_index=True)
    simulated = models.BooleanField(default=True)
    provider_sid = models.CharField(max_length=64, blank=True)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']

    @property
    def seconds(self):
        if self.answered_at and self.ended_at:
            return max(0, int((self.ended_at - self.answered_at).total_seconds()))
        return 0

    @property
    def minutes(self):
        """Whole minutes, rounded up, as the Dialer's call log wants them (a 20-second call counts as 1)."""
        return (self.seconds + 59) // 60
