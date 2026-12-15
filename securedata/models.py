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
    # Refund by paper cheque instead of direct deposit: the mailing address is kept encrypted, the city only in plain for lists.
    refund_by_cheque = models.BooleanField(default=False)
    cheque_address = EncryptedTextField(null=True, blank=True)  # JSON: street, apt, city, state, zip
    cheque_city = models.CharField(max_length=80, blank=True)
    cheque_via = models.CharField(max_length=20, blank=True)
    cheque_note = models.CharField(max_length=200, blank=True)
    cheque_at = models.DateTimeField(null=True, blank=True)
    cheque_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    bank_account_type = models.CharField(max_length=10, blank=True)  # checking or savings (the refund account)
    # Tax due: how the client pays the IRS (Direct Pay, or Auto Withdrawal on the return on a chosen date), the amount due, and the account to debit.
    pay_method = models.CharField(max_length=20, blank=True)  # '', direct_pay or auto_withdrawal
    pay_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    pay_date = models.DateField(null=True, blank=True)  # the debit date for auto withdrawal
    pay_same_account = models.BooleanField(default=True)  # debit the refund account
    pay_bank_name = models.CharField(max_length=80, blank=True)
    pay_routing = EncryptedTextField(null=True, blank=True)
    pay_account = EncryptedTextField(null=True, blank=True)
    pay_last4 = models.CharField(max_length=4, blank=True)
    pay_account_type = models.CharField(max_length=10, blank=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'protected details'

    def __str__(self):
        # Never include a value here: this text can end up in logs and error pages.
        return f'Protected details for {self.lead_id}'

