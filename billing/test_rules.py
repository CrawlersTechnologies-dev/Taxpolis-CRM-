from messaging.testutil import give_mailboxes
from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.utils import timezone

from audit.models import AuditEntry
from cases import services as case_services
from cases.models import CaseStatus
from leads.models import Lead, LeadSource

from . import refmodel
from .models import Invoice, Referral, ReferralGrant, ReferralOffer
from .tests import BillingTestCase, issue_token


class ReferralModelTests(BillingTestCase):
    """The client's reward model: the first 5 paid referrals refund the fee, then $20 / $40 / $100 by friend type; the friend gets $20 off."""

    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        self.source = LeadSource.objects.get(prefix='MT')
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def req(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def snap(self, who=None):
        return self.req(who or self.owner, 'get', '/api/admin/referral-rules').json()

    def rows(self):
        return self.req(self.billing, 'get', '/api/billing/referrals').json()['rows']

    def friend(self, n, status=CaseStatus.IN_PROGRESS, visa='H1B', types=None):
        lead = Lead.objects.create(lead_id=f'MT-17{n:02d}', name=f'Friend {n}', email=f'friend{n}@example.com', phone=f'21455503{n:02d}', visa=visa,
                                   source=self.source, owner=self.agent, created_by=self.owner)
        case, _ = case_services.get_or_create_case(lead, self.agent, '1040')
        case.status, case.file_types = status, types or []
        case.save()
        Referral.objects.create(lead=lead, referrer=self.case)
        return lead, case

    def test_defaults_and_owner_only(self):
        d = self.snap()
        self.assertEqual(d['model'], {'fee_back_at': 5, 'rates': {'student': 20.0, 'pro': 40.0, 'biz': 100.0}, 'trigger': 'pay', 'commission': 10.0})
        self.assertEqual((d['program']['friend_off'], d['program']['live'], d['program']['headline']), (20.0, True, 'Refer 5 friends, get your Taxpolis fee back'))
        self.assertEqual(ReferralOffer.objects.count(), 1)  # the one fee-refund milestone, kept by the system
        for who in (self.billing, self.agent):
            self.assertEqual(self.req(who, 'get', '/api/admin/referral-rules').status_code, 403)
            self.assertEqual(self.req(who, 'put', '/api/admin/referral-rules/model', {'fee_back_at': 3}).status_code, 403)
            self.assertEqual(self.req(who, 'put', '/api/admin/referral-rules/program', {'headline': 'x'}).status_code, 403)
        self.assertEqual(self.req(self.owner, 'post', '/api/admin/referral-rules/offers', {'n': 3, 'type': 'free'}).status_code, 404)  # the old milestone offers are gone

    def test_friend_types(self):
        l1, _ = self.friend(1, visa='OPT / F-1')
        l2, _ = self.friend(2, visa='H1B')
        l3, _ = self.friend(3, visa='Green card', types=['Business · LLC'])
        l4, _ = self.friend(4, visa='H1B', types=['Standard'])
        self.assertEqual([refmodel.friend_type(Lead.objects.get(pk=l.pk)) for l in (l1, l2, l3, l4)], ['student', 'pro', 'biz', 'pro'])

    def test_the_first_five_earn_the_fee_back_and_no_cash_then_the_rate_of_each_friend_type(self):
        for n in range(1, 5):
            self.friend(n)
        self.friend(5, visa='H1B')
        self.friend(6, visa='OPT / F-1')
        self.friend(7, visa='H1B', types=['Business · S-Corp'])
        self.friend(8, visa='H1B', status=CaseStatus.BILLING)  # not paid yet
        by = {r['name']: r for r in self.rows()}
        self.assertEqual([by[f'Friend {n}']['amount'] for n in range(1, 6)], [0.0] * 5)
        self.assertTrue(all(by[f'Friend {n}']['fee_count'] for n in range(1, 6)))
        self.assertEqual((by['Friend 6']['amount'], by['Friend 6']['ftype'], by['Friend 6']['pos']), (20.0, 'student', 6))
        self.assertEqual((by['Friend 7']['amount'], by['Friend 7']['ftype']), (100.0, 'biz'))
        self.assertEqual((by['Friend 8']['state'], by['Friend 8']['amount']), ('pending', 40.0))  # what a pro friend would earn once they pay
        g = self.req(self.billing, 'get', '/api/billing/referrals').json()['by_referrer'][0]
        self.assertEqual((g['successful'], g['fee_back'], g['earned']), (7, True, 120.0))

    def test_a_pending_friend_before_five_shows_no_cash(self):
        self.friend(1, status=CaseStatus.BILLING)
        r = self.rows()[0]
        self.assertEqual((r['state'], r['amount'], r['fee_count']), ('pending', 0.0, True))

    def test_paying_only_pays_the_cash_part_and_a_paid_reward_keeps_its_amount(self):
        for n in range(1, 6):
            self.friend(n)
        self.assertEqual(self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id}).status_code, 400)  # five fee-count friends: no cash
        self.friend(6, visa='OPT / F-1')
        self.friend(7, visa='H1B', types=['Business · LLC'])
        r = self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id})
        self.assertEqual((r.status_code, r.json()['paid'], r.json()['count']), (200, 120.0, 2))
        self.assertEqual(Referral.objects.filter(paid_at__isnull=False).count(), 2)
        self.assertEqual(mail.outbox[-1].to, ['kavita@example.com'])
        self.req(self.owner, 'put', '/api/admin/referral-rules/model', {'fee_back_at': 5, 'rates': {'student': 99, 'pro': 99, 'biz': 99}})
        by = {x['name']: x for x in self.rows()}
        self.assertEqual((by['Friend 6']['state'], by['Friend 6']['amount']), ('paid', 20.0))  # frozen at what it was paid at
        self.assertEqual(self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id}).status_code, 400)

    def test_the_owner_changes_the_model_and_it_is_checked(self):
        put = lambda **b: self.req(self.owner, 'put', '/api/admin/referral-rules/model', {'fee_back_at': 3, 'rates': {'student': 25, 'pro': 50, 'biz': 150}, **b})
        r = put()
        self.assertEqual((r.status_code, r.json()['model']['fee_back_at'], r.json()['model']['rates']['biz']), (200, 3, 150.0))
        self.assertEqual(ReferralOffer.objects.get().n, 3)  # the milestone follows the rule
        self.assertTrue(AuditEntry.objects.filter(action='admin.referral_rules', event='Changed the referral rewards').exists())
        for bad in ({'fee_back_at': 0}, {'fee_back_at': 'x'}, {'rates': {'student': -1, 'pro': 1, 'biz': 1}}, {'rates': {'student': 1}}, {'trigger': 'whenever'}):
            self.assertEqual(put(**bad).status_code, 400, bad)

    def test_the_fee_refund_is_listed_when_reached_and_applied_once(self):
        for n in range(1, 5):
            self.friend(n)
        self.assertEqual(self.snap()['grants'], [])  # four is not enough
        self.friend(5)
        d = self.snap()
        self.assertEqual([(g['referrer'], g['n'], g['count'], g['applied']) for g in d['grants']], [('Kavita Sharma', 5, 5, False)])
        body = {'referrer': self.case.case_id}
        self.assertEqual(self.req(self.agent, 'post', '/api/billing/referral-grants/apply', body).status_code, 403)
        r = self.req(self.billing, 'post', '/api/billing/referral-grants/apply', body)
        self.assertEqual((r.status_code, r.json()['grants'][0]['applied'], r.json()['grants'][0]['applied_by']), (200, True, 'Kiran B.'))
        self.assertEqual(self.req(self.billing, 'post', '/api/billing/referral-grants/apply', body).status_code, 400)
        self.assertEqual(ReferralGrant.objects.count(), 1)
        self.assertTrue(AuditEntry.objects.filter(action='billing.referral_grant').exists())

    def test_nothing_new_is_listed_while_the_programme_is_not_live(self):
        for n in range(1, 6):
            self.friend(n)
        self.req(self.owner, 'put', '/api/admin/referral-rules/program', {'headline': 'Later', 'starts': str(timezone.localdate() + timedelta(days=3)), 'friend_off': 20})
        self.assertEqual(self.snap()['grants'], [])

    def test_programme_headline_dates_and_friend_discount(self):
        put = lambda **b: self.req(self.owner, 'put', '/api/admin/referral-rules/program', b)
        today = timezone.localdate()
        r = put(headline='Spring offer', sub='Refer and save', starts=str(today + timedelta(days=5)), ends='', friend_off=15)
        self.assertEqual((r.status_code, r.json()['program']['live'], r.json()['program']['friend_off']), (200, False, 15.0))
        self.assertTrue(put(headline='Spring offer', starts=str(today - timedelta(days=1)), ends=str(today)).json()['program']['live'])
        self.assertEqual(put(headline='', sub='x').status_code, 400)
        self.assertEqual(put(headline='A', starts='2026-05-10', ends='2026-05-01').status_code, 400)
        self.assertEqual(put(headline='A', starts='not-a-date').status_code, 400)
        self.assertEqual(put(headline='A', friend_off=-1).status_code, 400)

    def test_the_trigger_decides_when_a_referral_counts(self):
        lead, case = self.friend(1, status=CaseStatus.BILLING)
        state = lambda: self.rows()[0]['state']
        self.assertEqual(state(), 'pending')
        self.req(self.owner, 'put', '/api/billing/referrals', {'trigger': 'signup'})
        self.assertEqual(state(), 'earned')
        self.req(self.owner, 'put', '/api/billing/referrals', {'trigger': 'filed'})
        self.assertEqual(state(), 'pending')
        case.status = CaseStatus.FILED
        case.save()
        self.assertEqual(state(), 'earned')
        self.assertEqual(self.req(self.owner, 'put', '/api/billing/referrals', {'trigger': 'whenever'}).status_code, 400)
        self.req(self.billing, 'put', '/api/billing/referrals', {'commission': 12})
        self.assertEqual(self.snap()['model']['trigger'], 'filed')  # leaving the trigger out keeps what is saved


class FriendDiscountTests(BillingTestCase):
    """The referred friend gets the fixed amount off their first invoice, automatically."""

    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        source = LeadSource.objects.get(prefix='MT')
        self.friend = Lead.objects.create(lead_id='MT-1601', name='Rohit Friend', email='rohit@example.com', phone='2145550301', source=source, owner=self.agent, created_by=self.owner)
        self.fcase, _ = case_services.get_or_create_case(self.friend, self.agent, '1040')
        from cases.models import CaseQuote
        CaseQuote.objects.create(case=self.fcase, by=self.cpa, lines=[{'svc': 'Federal', 'amt': 200}], total_amount=200)
        self.fcase.status = CaseStatus.BILLING
        self.fcase.save()

    def req(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def invoice(self, discount=0):
        r = self.req(self.billing, 'post', f'/api/cases/{self.fcase.case_id}/invoice', {'discount': discount, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 200, r.content)
        return Invoice.objects.get(case=self.fcase)

    def test_a_referred_friend_gets_twenty_dollars_off_on_top_of_billings_discount(self):
        Referral.objects.create(lead=self.friend, referrer=self.case)
        self.assertEqual(self.req(self.billing, 'get', f'/api/cases/{self.fcase.case_id}').json()['friendOff'], 20.0)  # Billing sees it coming
        inv = self.invoice(discount=30)
        self.assertEqual((inv.discount, inv.friend_discount, inv.total), (Decimal('50.00'), Decimal('20.00'), Decimal('150.00')))
        self.assertTrue(self.fcase.history.filter(text__contains='Referral discount $20.00 applied (referred by Kavita Sharma)').exists())

    def test_nobody_else_gets_it_and_it_is_not_repeated(self):
        inv = self.invoice()
        self.assertEqual((inv.discount, inv.friend_discount), (Decimal('0.00'), Decimal('0.00')))

    def test_the_owner_sets_the_amount_and_it_can_be_zero(self):
        Referral.objects.create(lead=self.friend, referrer=self.case)
        self.req(self.owner, 'put', '/api/admin/referral-rules/program', {'headline': 'x', 'friend_off': 0})
        self.assertEqual(self.invoice().friend_discount, Decimal('0.00'))

    def test_it_never_takes_the_bill_below_one_dollar_and_billings_floor_is_not_affected(self):
        Referral.objects.create(lead=self.friend, referrer=self.case)
        from cases.models import CaseQuote
        CaseQuote.objects.filter(case=self.fcase).update(fee_min=190)
        # Billing may go down to the CPA's minimum ($190); the friend's $20 is added on top (the prototype's default)
        inv = self.invoice(discount=10)
        self.assertEqual((inv.friend_discount, inv.total), (Decimal('20.00'), Decimal('170.00')))
        self.assertEqual(self.req(self.billing, 'post', f'/api/cases/{self.fcase.case_id}/invoice', {'discount': 11}).status_code, 400)  # already invoiced
