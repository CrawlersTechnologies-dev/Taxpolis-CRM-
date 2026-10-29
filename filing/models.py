from django.db import models
from django.utils import timezone

from accounts.models import Profile

IRS_STATUSES = [('filed', 'Filed'), ('received', 'Received'), ('accepted', 'Accepted'), ('done', 'Refund issued / paid'), ('rejected', 'Rejected')]
METHODS = ['E-file', 'Paper filing']


class CaseFiling(models.Model):
    """The return was filed: how, when, and where the IRS (and the state) have got to with it."""

    case = models.OneToOneField('cases.Case', on_delete=models.CASCADE, related_name='filing_record')
    filed_at = models.DateTimeField(default=timezone.now)
    filed_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    method = models.CharField(max_length=20, default='E-file')
    fed_status = models.CharField(max_length=10, choices=IRS_STATUSES, default='filed')
    fed_updated_at = models.DateTimeField(default=timezone.now)
    state_status = models.CharField(max_length=10, choices=IRS_STATUSES, null=True, blank=True)  # None when there is no state return
    state_updated_at = models.DateTimeField(null=True, blank=True)


class ClientInformed(models.Model):
    """Support told the client the return was filed (and what to expect)."""

    filing = models.ForeignKey(CaseFiling, on_delete=models.CASCADE, related_name='informed')
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    emailed = models.BooleanField(default=False)

    class Meta:
        ordering = ['at']
