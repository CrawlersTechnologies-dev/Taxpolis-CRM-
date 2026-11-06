from django.db import models
from django.utils import timezone

from accounts.models import Profile

TEAMS = ['billing', 'process', 'cpa', 'caller']  # Support keeps its own ticket flow (Tickets); these are the other teams
CATEGORIES = ['Payment / dues', 'Documents', 'Estimate / fee', 'Filing', 'Client contact', 'Other']
PRIORITIES = ['Normal', 'High', 'Urgent']
DUE_HOURS = {'Urgent': 2, 'High': 6, 'Normal': 24}


class InhouseTicket(models.Model):
    """A request from one team to another about a client's case or lead. Not seen by the client."""

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        WORKING = 'working', 'In progress'
        RESOLVED = 'resolved', 'Resolved'

    ticket_id = models.CharField(max_length=20, unique=True, blank=True)
    team = models.CharField(max_length=10, db_index=True)  # the team it is sent to
    owner = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='inhouse_owned')  # who in that team has it
    raised_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='inhouse_raised')
    raised_role = models.CharField(max_length=20)
    case = models.ForeignKey('cases.Case', null=True, blank=True, on_delete=models.SET_NULL, related_name='inhouse_tickets')
    lead = models.ForeignKey('leads.Lead', null=True, blank=True, on_delete=models.CASCADE, related_name='inhouse_tickets')
    source_ticket = models.ForeignKey('tickets.Ticket', null=True, blank=True, on_delete=models.SET_NULL, related_name='sent_to_teams')  # a client ticket sent on to a team
    category = models.CharField(max_length=30)
    priority = models.CharField(max_length=10, default='Normal')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    due_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    escalated_at = models.DateTimeField(null=True, blank=True)  # the Owner and the team were told it is overdue
    last_reminder_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.ticket_id:
            self.ticket_id = f'IT-{100 + self.pk}'
            super().save(update_fields=['ticket_id'])

    def __str__(self):
        return f'{self.ticket_id} · {self.category}'


class InhouseMessage(models.Model):
    ticket = models.ForeignKey(InhouseTicket, on_delete=models.CASCADE, related_name='messages')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    text = models.TextField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['at', 'id']
