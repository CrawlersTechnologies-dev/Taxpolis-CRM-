"""The client's referral model: the first N paid referrals earn the client their fee back (no cash); after that every friend earns
a cash reward by friend type (student / professional / business). The referred friend gets a fixed amount off their first invoice.
Money is only ever tracked here: Billing refunds the fee or pays the reward outside the CRM and marks it done."""
import re
from decimal import Decimal

from cases.models import CaseStatus

from .models import Referral, ReferralOffer, ReferralRule

TYPES = [('student', 'Student / simple return', 'F-1, OPT, J-1, one W-2'), ('pro', 'Working professional', 'H1B, green card, rental or stock income'),
         ('biz', 'Business owner', 'LLC, S-Corp, C-Corp')]
CONFIRMED = {CaseStatus.IN_PROGRESS, CaseStatus.ESIGN, CaseStatus.VERIFIED, CaseStatus.FILED, CaseStatus.CLOSED}
FILED = {CaseStatus.FILED, CaseStatus.CLOSED}
TRIGGERS = [('pay', 'Referred client’s payment is confirmed'), ('filed', 'Referred client’s return is filed'), ('signup', 'Friend signs up')]
NOT_ELIGIBLE = {'not_interested', 'dnc', 'wrong'}


def rule():
    return ReferralRule.objects.get_or_create(pk=1)[0]


def rates(current=None):
    r = current or rule()
    return {'student': r.rate_student, 'pro': r.rate_pro, 'biz': r.rate_biz}


def friend_type(lead):
    """From the friend's file type and visa: business file types = business owner, F-1 / OPT / J-1 = student, everyone else = professional."""
    case = getattr(lead, 'case', None)
    types = ' '.join(case.file_types or []) if case else ''
    if 'Business' in types or re.search(r'LLC|S-?Corp|C-?Corp|business', (case.return_type if case else '') or '', re.I):
        return 'biz'
    if re.search(r'F-?1|OPT|J-?1|student', lead.visa or '', re.I):
        return 'student'
    return 'pro'


def counts(case, trigger):
    if not case:
        return False
    return True if trigger == 'signup' else case.status in (FILED if trigger == 'filed' else CONFIRMED)


def state_of(r, current=None):
    if r.paid_at:
        return 'paid'
    case = getattr(r.lead, 'case', None)
    if counts(case, (current or rule()).trigger):
        return 'earned'
    return 'not_eligible' if r.lead.status in NOT_ELIGIBLE else 'pending'


def priced(referrals, current=None):
    """{referral id: {state, ftype, pos, amount, fee_count}} for one client's referrals, in the order the friends qualified.

    A reward already paid keeps the amount it was paid at. A friend who has not qualified yet shows what they would earn next."""
    current = current or rule()
    rate, n = rates(current), current.fee_back_at
    rows = {r.pk: {'state': state_of(r, current), 'ftype': friend_type(r.lead)} for r in referrals}
    ok = sorted((r for r in referrals if rows[r.pk]['state'] in ('earned', 'paid')),
                key=lambda r: ((getattr(r.lead, 'case', None) and r.lead.case.status_since) or r.created_at, r.pk))
    for i, r in enumerate(ok, 1):
        row = rows[r.pk]
        row['pos'], row['fee_count'] = i, i <= n
        row['amount'] = r.paid_amount if r.paid_at else (Decimal('0') if i <= n else rate[row['ftype']])
    for r in referrals:
        row = rows[r.pk]
        if 'pos' not in row:
            row['pos'], row['fee_count'] = None, len(ok) < n
            row['amount'] = Decimal('0') if len(ok) < n else rate[row['ftype']]
    return rows


def by_referrer():
    out = {}
    for r in Referral.objects.select_related('lead', 'lead__case', 'referrer', 'referrer__lead', 'referrer__lead__payout_method').order_by('created_at', 'pk'):
        out.setdefault(r.referrer_id, []).append(r)
    return out


def fee_offer():
    """The single fee-refund milestone, kept in step with the rule so 'applied' can be recorded against it."""
    n = rule().fee_back_at
    ReferralOffer.objects.exclude(type='refund').delete()
    o = ReferralOffer.objects.filter(type='refund').first()
    if not o:
        return ReferralOffer.objects.create(n=n, type='refund', value=0, on=True)
    if o.n != n or not o.on:
        o.n, o.on = n, True
        o.save(update_fields=['n', 'on'])
    return o


def friend_off_for(lead, current=None, cached=False):
    """What the referred friend gets off the first invoice (0 when nobody referred them). `cached=True` uses the referral already loaded
    with the lead (the case list); otherwise the database is asked, so a new referral is always seen."""
    if cached:
        try:
            lead.referral
        except Referral.DoesNotExist:
            return Decimal('0')
    elif not Referral.objects.filter(lead=lead).exists():
        return Decimal('0')
    return (current or rule()).friend_off
