from django.db import models
from django.utils import timezone

from accounts.models import Profile

CATEGORIES = ['Risky language', 'Untouched leads', 'Missed call backs', 'No response to client', 'Late response', 'Data handling', 'Attendance', 'Other']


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


class ScanRule(models.Model):
    """A risky phrase Compliance watches for in what staff write. pattern is a regular expression, matched without regard to case."""

    label = models.CharField(max_length=80)
    pattern = models.CharField(max_length=300)
    severity = models.CharField(max_length=10, default='High')
    text_only = models.BooleanField(default=False)  # True: only chat-style channels, not email or calls
    off = models.BooleanField(default=False)

    class Meta:
        ordering = ['id']


class Review(models.Model):
    """Compliance verdict on one email or call note. kind + ref say which one."""

    kind = models.CharField(max_length=10)
    ref = models.PositiveBigIntegerField()
    status = models.CharField(max_length=10)  # 'violation' or 'clean'
    note = models.CharField(max_length=300, blank=True)
    by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [('kind', 'ref')]


class SigninReview(models.Model):
    """Compliance's decision on one flagged sign-in (an AuthEvent): confirmed fine, or escalated into an incident."""

    event = models.OneToOneField('signin.AuthEvent', on_delete=models.CASCADE, related_name='review')
    result = models.CharField(max_length=40)
    by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    at = models.DateTimeField(default=timezone.now)


class LoginAlertSettings(models.Model):
    """Who is told about suspicious sign-ins, and what counts as suspicious (the row with id 1)."""

    on = models.BooleanField(default=True)
    mode = models.CharField(max_length=4, default='sus')  # sus = suspicious only, all = every sign-in
    rules = models.JSONField(default=dict)  # rule key -> on/off; a missing key is on
    fail_n = models.PositiveSmallIntegerField(default=3)
    recipients = models.JSONField(default=list)  # [{id, name, email, phone, on}]
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    @classmethod
    def get(cls):
        row, made = cls.objects.get_or_create(pk=1)
        if made:
            row.rules = {k: True for k in ('fail', 'ip', 'device', 'conc', 'odd')}
            row.save(update_fields=['rules'])
        return row


class LoginAlert(models.Model):
    """One alert that was sent (or a test), kept as a log."""

    at = models.DateTimeField(default=timezone.now, db_index=True)
    event = models.ForeignKey('signin.AuthEvent', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    person = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    email = models.EmailField(blank=True)
    kind = models.CharField(max_length=5)  # sus, info or test
    flags = models.JSONField(default=list)
    body = models.TextField()
    to = models.JSONField(default=list)
    status = models.CharField(max_length=120)

    class Meta:
        ordering = ['-at', '-id']
