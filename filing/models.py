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


class PastFile(models.Model):
    """A file from before the CRM, brought in from the old Google Sheet. It lives in the Filed archive like a closed case."""

    file_no = models.CharField(max_length=40, unique=True)
    old_file_no = models.CharField(max_length=40, blank=True)
    lead_code = models.CharField(max_length=40, blank=True)  # the old sheet's lead ID, as written
    name = models.CharField(max_length=120)
    email = models.CharField(max_length=120, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    kind = models.CharField(max_length=4, default='REG')  # REG, AMD, NEC, LLC or K1
    year = models.PositiveSmallIntegerField()
    file_type = models.CharField(max_length=60, blank=True)
    filed_on = models.DateField(null=True, blank=True)
    refund = models.CharField(max_length=10, blank=True)  # refund, due or nil
    agent_name = models.CharField(max_length=80, blank=True)
    referred_by = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=300, blank=True)
    imported_at = models.DateTimeField(default=timezone.now)
    imported_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-filed_on', '-id']
