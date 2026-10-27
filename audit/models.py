from django.db import models


class AuditLogError(Exception):
    """Raised when something tries to change or delete the audit log."""


class AuditQuerySet(models.QuerySet):
    """The log is append-only: no bulk edits and no deletes from the app."""

    def update(self, *args, **kwargs):
        raise AuditLogError('The audit log cannot be changed.')

    def bulk_update(self, *args, **kwargs):
        raise AuditLogError('The audit log cannot be changed.')

    def delete(self):
        raise AuditLogError('The audit log cannot be deleted.')


class AuditEntry(models.Model):
    """One line of "who did what, and when". Never edited, never deleted.

    Each entry stores a fingerprint (`hash`) of its own content plus the
    previous entry's fingerprint, so changing or removing any old entry breaks
    the chain and `manage.py verify_audit` (or the Verify button) shows it.
    On PostgreSQL a database trigger also refuses UPDATE and DELETE.
    """

    class Result(models.TextChoices):
        OK = 'ok', 'ok'
        ALERT = 'alert', 'alert'      # worth a second look (an export, an odd hour)
        BLOCKED = 'blocked', 'blocked'  # the system refused it

    at = models.DateTimeField(db_index=True)
    # A plain number and a text label, not a link: the log must outlive the account.
    user_id = models.IntegerField(null=True, blank=True, db_index=True)
    user_label = models.CharField(max_length=200, blank=True)
    # A short code like "lead.view" or "login.ok"; the first part groups entries for the filters.
    action = models.CharField(max_length=40, db_index=True)
    event = models.CharField(max_length=200)
    record = models.CharField(max_length=300, blank=True)
    result = models.CharField(max_length=10, choices=Result.choices, default=Result.OK, db_index=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64, unique=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f'{self.at:%Y-%m-%d %H:%M} {self.user_label} · {self.event}'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditLogError('The audit log cannot be changed.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditLogError('The audit log cannot be deleted.')


class AuditHead(models.Model):
    """One row: the fingerprint of the newest entry. Locked while a new entry is written,
    so two people acting at the same moment still form one unbroken chain."""

    last_hash = models.CharField(max_length=64)
