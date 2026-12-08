from django.db import models
from django.utils import timezone

from accounts.models import Profile
from securedata.fields import EncryptedTextField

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


class IrsDues(models.Model):
    """What a client owes the IRS / the state after filing, and how it gets paid. See filing/dues.py."""

    case = models.OneToOneField('cases.Case', on_delete=models.CASCADE, related_name='irs_dues')
    fed = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    state = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    method = models.CharField(max_length=10, default='support')  # support, debit, self, plan
    status = models.CharField(max_length=10, default='open')  # open, helping, cleared
    note = models.CharField(max_length=300, blank=True)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    owner = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')  # the Support person helping
    how = models.CharField(max_length=80, blank=True)
    cleared_note = models.CharField(max_length=300, blank=True)
    cleared_at = models.DateTimeField(null=True, blank=True)
    cleared_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # IRS direct debit: the account is encrypted, only the last 4 digits are kept in the open.
    debit_authorised = models.BooleanField(default=False)
    debit_fed = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    debit_state = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    debit_date = models.DateField(null=True, blank=True)
    debit_via = models.CharField(max_length=20, blank=True)
    debit_holder = models.CharField(max_length=80, blank=True)
    debit_bank = models.CharField(max_length=80, blank=True)
    debit_type = models.CharField(max_length=10, blank=True)
    debit_routing = EncryptedTextField(null=True, blank=True)
    debit_account = EncryptedTextField(null=True, blank=True)
    debit_last4 = models.CharField(max_length=4, blank=True)
    debit_same = models.BooleanField(default=False)  # the refund account was reused
    debit_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    debit_at = models.DateTimeField(null=True, blank=True)
    entered_at = models.DateTimeField(null=True, blank=True)  # the CPA put it on the return
    entered_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


class ReturnCopy(models.Model):
    """The filed return (PDF) a CPA or Support puts on the file for the client to download from the portal.
    Stored like client documents: the bytes are on disk, encrypted, under a random name; every version is kept and the newest is shown."""

    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='return_copies')
    version = models.PositiveSmallIntegerField()
    blob = models.CharField(max_length=40, unique=True)  # the random file name on disk
    original_name = models.CharField(max_length=200)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)  # of the plain file, to prove it was not changed
    uploaded_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['case', 'version'], name='one_return_copy_per_version')]
