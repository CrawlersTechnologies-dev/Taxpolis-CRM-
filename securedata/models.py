from django.db import models

from accounts.models import Profile

from .fields import EncryptedTextField


class ProtectedDetails(models.Model):
    """A lead or client's SSN / ITIN and bank details, stored encrypted.

    The full values are encrypted. The last four digits are kept in plain
    columns only so screens can show "•••-••-1234" without decrypting
    anything. Seeing a full value goes through `services.reveal`, which
    writes to the audit log first.
    """

    lead = models.OneToOneField('leads.Lead', on_delete=models.CASCADE, related_name='protected')
    ssn = EncryptedTextField(null=True, blank=True)
    ssn_last4 = models.CharField(max_length=4, blank=True)
    bank_name = models.CharField(max_length=80, blank=True)
    bank_routing = EncryptedTextField(null=True, blank=True)
    bank_account = EncryptedTextField(null=True, blank=True)
    bank_last4 = models.CharField(max_length=4, blank=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'protected details'

    def __str__(self):
        # Never include a value here: this text can end up in logs and error pages.
        return f'Protected details for {self.lead_id}'
