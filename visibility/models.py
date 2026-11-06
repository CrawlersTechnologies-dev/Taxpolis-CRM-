from django.db import models

from accounts.models import Profile


class Rule(models.Model):
    """One visibility setting the Owner chose (key: fee, closed or irs). No row means the shipped default."""

    key = models.CharField(max_length=20, unique=True)
    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
