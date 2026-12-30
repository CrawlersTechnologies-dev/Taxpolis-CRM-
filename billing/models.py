from decimal import Decimal

from django.db import models, transaction
from django.utils import timezone

from accounts.models import Profile

METHODS = ['Bank transfer', 'Zelle', 'Wise', 'Razorpay', 'Cheque']  # what Billing can pick by hand
CARD_METHOD = 'Card (Stripe)'  # only ever set by the Stripe notice


class Invoice(models.Model):
    """The bill for one case: the CPA's fee less any discount. Payments are recorded against it."""

    case = models.OneToOneField('cases.Case', on_delete=models.PROTECT, related_name='invoice')
    number = models.CharField(max_length=20, unique=True)
    fee = models.DecimalField(max_digits=10, decimal_places=2)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    channel = models.CharField(max_length=40, blank=True)
    shared_at = models.DateTimeField(default=timezone.now)
    shared_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    reminders = models.PositiveSmallIntegerField(default=0)
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    friend_discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)  # the part of `discount` that is the referred-friend $ off
    pay_link = models.URLField(max_length=500, blank=True)  # where the client pays (Billing's own link, or the Owner's default); empty = Billing shares the ways to pay

    class Meta:
        ordering = ['-shared_at']

    def __str__(self):
        return f'{self.number} · ${self.total}'

    @property
    def total(self):
        return self.fee - self.discount

    @property
    def paid(self):
        return sum((p.amount for p in self.payments.all()), Decimal('0'))

    @property
    def balance(self):
        return self.total - self.paid

    @classmethod
    def allocate_number(cls):
        with transaction.atomic():
            last = cls.objects.select_for_update().order_by('-number').first()
            n = int(last.number.split('-')[1]) + 1 if last else 7001
            return f'INV-{n}'


class Payment(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    method = models.CharField(max_length=40)
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    external_id = models.CharField(max_length=120, null=True, blank=True, unique=True)  # the Stripe session, for card payments

    class Meta:
        ordering = ['at', 'id']


class ReferralRule(models.Model):
    """The one referral rule (row 1). The first `fee_back_at` paid referrals earn the client their fee back (no cash); after that
    every friend earns a cash reward by friend type. The referred friend gets `friend_off` off their first invoice."""

    default_commission = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    trigger = models.CharField(max_length=10, default='pay')  # when a referral counts: pay, filed or signup
    fee_back_at = models.PositiveSmallIntegerField(default=5)
    rate_student = models.DecimalField(max_digits=10, decimal_places=2, default=20)
    rate_pro = models.DecimalField(max_digits=10, decimal_places=2, default=40)
    rate_biz = models.DecimalField(max_digits=10, decimal_places=2, default=100)
    headline = models.CharField(max_length=120, default='Refer 5 friends, get your Taxpolis fee back')
    sub = models.CharField(max_length=200, default='After 5, earn $20 to $100 for every friend who files with us.')
    starts = models.DateField(null=True, blank=True)
    ends = models.DateField(null=True, blank=True)
    friend_off = models.DecimalField(max_digits=10, decimal_places=2, default=20)  # what the referred friend gets off their first filing


class Referral(models.Model):
    """This lead was referred by that client. Earned once the lead's own payment is confirmed; paid when Billing marks it."""

    lead = models.OneToOneField('leads.Lead', on_delete=models.CASCADE, related_name='referral')
    referrer = models.ForeignKey('cases.Case', on_delete=models.PROTECT, related_name='referrals_made')
    added_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    via = models.CharField(max_length=20, blank=True)  # how the staff member got the friend's details: phone call, WhatsApp, email, in person
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)  # the reward at the time it was paid
    paid_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    paid_method = models.CharField(max_length=120, blank=True)  # how it was paid, from the client's payout method at the time
    # A friend added by staff or through a client's invite waits for the Owner or Compliance before anyone calls them (the client's rule, 29 Dec 2026).
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


PAYOUT_METHODS = ['Zelle', 'PayPal', 'Bank transfer (US)']


class PayoutMethod(models.Model):
    """Where a client wants their referral rewards sent. Never a full bank account: for a bank transfer only the last four digits,
    and Billing confirms the rest with the client before paying."""

    lead = models.OneToOneField('leads.Lead', on_delete=models.CASCADE, related_name='payout_method')
    method = models.CharField(max_length=20)
    detail = models.CharField(max_length=100)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.method} · {self.detail}'


class ReferralAsk(models.Model):
    """An agent asked a client to refer friends (by WhatsApp, email or SMS). Kept so the screen can show when each client was last asked."""

    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='referral_asks')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    channel = models.CharField(max_length=20)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-at', '-id']


class ReferralOpen(models.Model):
    """Someone opened a client's referral link (the sign-up page with ?ref=CODE). Counted once per browser visit;
    nothing about the visitor is kept. Gives the Referrals page its "Link opens" numbers."""

    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='referral_opens')
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-at', '-id']


class BillingCall(models.Model):
    """A call Billing made (or tried) to a client about the estimate, a payment or bank details. Logged by hand after the call."""

    case = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='billing_calls')
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    outcome = models.CharField(max_length=60)
    notes = models.TextField(blank=True)
    duration = models.PositiveIntegerField(default=0)  # seconds, 0 when not known
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-at', '-id']


class ReferralOffer(models.Model):
    """A milestone offer: "Refer N friends and get ..."."""

    FREE, REFUND, PCT, CASH = 'free', 'refund', 'pct', 'cash'
    TYPES = [(FREE, 'Free tax filing (fee waived)'), (REFUND, 'Refund of fee already paid'), (PCT, 'Discount on filing fee (%)'), (CASH, 'Cash bonus ($)')]

    n = models.PositiveSmallIntegerField()
    type = models.CharField(max_length=10, choices=TYPES)
    value = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    on = models.BooleanField(default=True)

    class Meta:
        ordering = ['n', 'id']

    def label(self):
        v = self.value.normalize() if self.value else 0
        return {'free': 'Free tax filing', 'refund': 'Your paid fee refunded', 'pct': f'{v:f}% off your filing fee', 'cash': f'${v:f} cash bonus'}[self.type]


class ReferralGrant(models.Model):
    """Billing applied a milestone offer to a client (a discount on their next invoice, or a bonus paid)."""

    referrer = models.ForeignKey('cases.Case', on_delete=models.CASCADE, related_name='referral_grants')
    offer = models.ForeignKey(ReferralOffer, on_delete=models.CASCADE, related_name='grants')
    applied_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    applied_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [('referrer', 'offer')]
