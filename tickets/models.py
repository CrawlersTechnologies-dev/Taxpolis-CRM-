from datetime import timedelta

from django.db import models
from django.utils import timezone

from accounts.models import Profile

# Hours to first answer, by priority (the prototype's SLA table).
SLA_HOURS = {'Urgent': 4, 'High': 8, 'Normal': 24}
PRIORITIES = list(SLA_HOURS)
CHANNELS = ['Email', 'WhatsApp', 'Call', 'Portal']
CATEGORIES = ['Refund status', 'IRS notice', 'Document issue', 'Billing', 'Other']


class Ticket(models.Model):
    """One request from a client, or raised by staff on a client's behalf."""

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        CLOSED = 'closed', 'Closed'

    class Source(models.TextChoices):
        CLIENT = 'client', 'Client'
        AGENT = 'agent', 'Agent'
        BILLING = 'billing', 'Billing'
        CPA = 'cpa', 'CPA'
        TEAM = 'team', 'Other team'

    # TK-1001, TK-1002 …, made from the row number so two people can never get the same one.
    ticket_id = models.CharField(max_length=20, unique=True, blank=True)
    lead = models.ForeignKey('leads.Lead', on_delete=models.CASCADE, related_name='tickets')
    subject = models.CharField(max_length=200)
    channel = models.CharField(max_length=20, default='Email')
    category = models.CharField(max_length=30, default='Other')
    priority = models.CharField(max_length=10, default='Normal')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    owner = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='owned_tickets')
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.TEAM, db_index=True)
    raised_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='raised_tickets')
    first_response_at = models.DateTimeField(null=True, blank=True)
    csat = models.PositiveSmallIntegerField(null=True, blank=True)  # 1 to 5, filled when the client answers the survey
    csat_sent = models.BooleanField(default=False)
    contacted_at = models.DateTimeField(null=True, blank=True)  # Support has phoned the client about it
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # Resolve with a note: what Support did, which the client sees in their portal.
    resolution = models.CharField(max_length=500, blank=True)
    resolution_channel = models.CharField(max_length=20, blank=True)
    resolved_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.ticket_id:
            self.ticket_id = f'TK-{1000 + self.pk}'
            super().save(update_fields=['ticket_id'])

    @property
    def sla_due(self):
        return self.created_at + timedelta(hours=SLA_HOURS.get(self.priority, 24))

    def __str__(self):
        return f'{self.ticket_id} · {self.subject}'


class TicketMessage(models.Model):
    """One line in a ticket's conversation. `kind` is who said it: the client, staff, or the system."""

    class Kind(models.TextChoices):
        CLIENT = 'client', 'Client'
        AGENT = 'agent', 'Staff'
        SYSTEM = 'sys', 'System'

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='messages')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    text = models.TextField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['at', 'id']


RESOLVE_CHANNELS = ['Phone call', 'WhatsApp', 'Email', 'SMS']

CALL_OUTCOMES = ['Connected · issue sorted', 'Connected · needs follow-up', 'Call back later', 'No answer', 'Left a voicemail', 'Wrong number']


class TicketCall(models.Model):
    """A call Support made (or tried) to a client about a ticket. Logged by hand after the call."""

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='calls')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    outcome = models.CharField(max_length=40)
    notes = models.CharField(max_length=500, blank=True)
    duration = models.PositiveIntegerField(default=0)  # seconds, 0 when not known
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-at', '-id']


class CpaCall(models.Model):
    """A call booked between a client and a CPA (Knowledge base -> Book a CPA call)."""

    class Status(models.TextChoices):
        BOOKED = 'booked', 'Booked'
        CANCELLED = 'cancelled', 'Cancelled'

    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='cpa_calls')
    cpa = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='cpa_calls')
    starts_at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.BOOKED)
    booked_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['starts_at']
        constraints = [models.UniqueConstraint(fields=['cpa', 'starts_at'], condition=models.Q(status='booked'), name='one_booking_per_cpa_slot')]
