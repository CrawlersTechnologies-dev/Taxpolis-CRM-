from django.db import models
from django.utils import timezone

from accounts.models import Profile

CATEGORIES = ['Risky language', 'Untouched leads', 'Late response', 'Data handling', 'Attendance', 'Other']


class Warning(models.Model):
    """A notice or warning Compliance sends to one team member, who must acknowledge it."""

    class Severity(models.TextChoices):
        NOTICE = 'Notice', 'Notice'
        WARNING = 'Warning', 'Warning'
        FINAL = 'Final warning', 'Final warning'

    warning_id = models.CharField(max_length=20, unique=True, blank=True)
    person = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='warnings')
    severity = models.CharField(max_length=20, choices=Severity.choices)
    category = models.CharField(max_length=40)
    reason = models.TextField()
    issued_by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    reply = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.warning_id:
            self.warning_id = f'W-{100 + self.pk}'
            super().save(update_fields=['warning_id'])


INCIDENT_CATEGORIES = ['Complaint: pricing', 'Complaint: service', 'Suspicious access', 'Data breach (suspected)', 'Corrective action']
INCIDENT_STATUSES = ['Open', 'Investigating', 'Retraining', 'Resolved', 'Closed']


class Incident(models.Model):
    """A complaint, suspicious access or corrective action that Compliance follows up."""

    incident_id = models.CharField(max_length=20, unique=True, blank=True)
    category = models.CharField(max_length=40)
    notes = models.TextField(blank=True)
    owner = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='owned_incidents')
    opened_by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=20, default='Open', db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.incident_id:
            self.incident_id = f'INC-{30 + self.pk}'
            super().save(update_fields=['incident_id'])
