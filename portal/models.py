import uuid

from django.db import models

from accounts.models import Profile


class ClientCode(models.Model):
    """One emailed client sign-in: a 6-digit code and a link, both for the same sign-in.

    Only keyed hashes are kept. It works once, for 15 minutes, and locks after 5 wrong codes."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='+')
    code_hash = models.CharField(max_length=64)
    link_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    wrong_tries = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    replaced = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']
