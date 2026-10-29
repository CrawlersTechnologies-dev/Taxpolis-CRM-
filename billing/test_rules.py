from datetime import timedelta

from django.core import mail
from django.utils import timezone

from audit.models import AuditEntry
from cases import services as case_services
from cases.models import CaseStatus
from leads.models import Lead, LeadSource

from .models import Referral, ReferralGrant, ReferralOffer
from .tests import BillingTestCase, issue_token


class ReferralRulesTests(BillingTestCase):
    """The Admin → Referral rules screen: offers, the programme dates, triggers, the monthly cap and applying milestones."""

    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        self.source = LeadSource.objects.get(prefix='MT')

    def req(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def snap(self, who=None):
        return self.req(who or self.owner, 'get', '/api/admin/referral-rules').json()

    def friend(self, n, status=CaseStatus.IN_PROGRESS):
        lead = Lead.objects.create(lead_id=f'MT-17{n:02d}', name=f'Friend {n}', email=f'friend{n}@example.com', phone=f'21455503{n:02d}',
                                   source=self.source, owner=self.agent, created_by=self.owner)
        case, _ = case_services.get_or_create_case(lead, self.agent, '1040')
        case.status = status
        case.save()
        Referral.objects.create(lead=lead, referrer=self.case)
        return lead, case

    def test_defaults_and_owner_only(self):
        d = self.snap()
        self.assertEqual((d['rule']['amount'], d['rule']['cap'], d['rule']['trigger'], d['program']['live']), (50.0, 0.0, 'pay', True))
        self.assertEqual(d['offers'], [])
        for who in (self.billing, self.agent):
            self.assertEqual(self.req(who, 'get', '/api/admin/referral-rules').status_code, 403)
            self.assertEqual(self.req(who, 'post', '/api/admin/referral-rules/offers', {'n': 3, 'type': 'free'}).status_code, 403)
            self.assertEqual(self.req(who, 'put', '/api/admin/referral-rules/program', {'headline': 'x'}).status_code, 403)

    def test_owner_adds_edits_toggles_and_deletes_offers(self):
        post = lambda **b: self.req(self.owner, 'post', '/api/admin/referral-rules/offers', b)
        self.assertEqual(post(n=1, type='cash', value=25).status_code, 201)
        r = post(n=3, type='pct', value=50)
        self.assertEqual([o['label'] for o in r.json()['offers']], ['$25 cash bonus', '50% off your filing fee'])
        self.assertEqual(post(n=3, type='free').status_code, 400)  # one offer per number of friends
        for bad in ({'n': 0, 'type': 'free'}, {'n': 2, 'type': 'pct', 'value': 150}, {'n': 2, 'type': 'cash', 'value': 0}, {'n': 2, 'type': 'gold'}, {'n': 'x', 'type': 'free'}):
            self.assertEqual(post(**bad).status_code, 400, bad)
        pk = ReferralOffer.objects.get(n=3).pk
        self.assertEqual(self.req(self.owner, 'put', f'/api/admin/referral-rules/offers/{pk}', {'n': 5, 'type': 'free'}).status_code, 200)
        self.assertEqual(ReferralOffer.objects.get(pk=pk).label(), 'Free tax filing')
        self.req(self.owner, 'put', f'/api/admin/referral-rules/offers/{pk}', {'on': False})
        self.assertFalse(ReferralOffer.objects.get(pk=pk).on)
        self.assertEqual(self.req(self.owner, 'delete', f'/api/admin/referral-rules/offers/{pk}').status_code, 200)
        self.assertEqual(self.req(self.owner, 'delete', f'/api/admin/referral-rules/offers/{pk}').status_code, 404)
        self.assertGreaterEqual(AuditEntry.objects.filter(action='admin.referral_rules').count(), 5)

    def test_programme_headline_dates_and_friend_discount(self):
        put = lambda **b: self.req(self.owner, 'put', '/api/admin/referral-rules/program', b)
        today = timezone.localdate()
        r = put(headline='Spring offer', sub='Refer and save', starts=str(today + timedelta(days=5)), ends='', friend_off=15)
        self.assertEqual((r.status_code, r.json()['program']['live'], r.json()['program']['friend_off']), (200, False, 15.0))  # starts in the future
        self.assertTrue(put(headline='Spring offer', starts=str(today - timedelta(days=1)), ends=str(today)).json()['program']['live'])
        self.assertEqual(put(headline='', sub='x').status_code, 400)
        self.assertEqual(put(headline='A', starts='2026-05-10', ends='2026-05-01').status_code, 400)
        self.assertEqual(put(headline='A', starts='not-a-date').status_code, 400)
        self.assertEqual(put(headline='A', friend_off=-1).status_code, 400)

    def test_milestones_are_earned_listed_and_applied_once(self):
        ReferralOffer.objects.create(n=2, type='pct', value=50)
        self.friend(1)
        self.assertEqual(self.snap()['grants'], [])  # one friend is not enough
        self.friend(2)
        d = self.snap()
        self.assertEqual([(g['referrer'], g['n'], g['applied']) for g in d['grants']], [('Kavita Sharma', 2, False)])
        self.assertEqual(d['offers'][0]['earned'], 1)
        body = {'referrer': self.case.case_id, 'offer': d['grants'][0]['offer_id']}
        self.assertEqual(self.req(self.agent, 'post', '/api/billing/referral-grants/apply', body).status_code, 403)
        r = self.req(self.billing, 'post', '/api/billing/referral-grants/apply', body)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['grants'][0]['applied'], r.json()['grants'][0]['applied_by']), (True, 'Kiran B.'))
        self.assertEqual(self.req(self.billing, 'post', '/api/billing/referral-grants/apply', body).status_code, 400)  # only once
        self.assertEqual(ReferralGrant.objects.count(), 1)
        self.assertTrue(AuditEntry.objects.filter(action='billing.referral_grant').exists())

    def test_nothing_new_is_earned_while_the_programme_is_not_live(self):
        ReferralOffer.objects.create(n=1, type='free')
        self.friend(1)
        self.req(self.owner, 'put', '/api/admin/referral-rules/program', {'headline': 'Later', 'starts': str(timezone.localdate() + timedelta(days=3))})
        self.assertEqual(self.snap()['grants'], [])

    def test_the_trigger_decides_when_a_referral_counts(self):
        lead, case = self.friend(1, status=CaseStatus.BILLING)  # a case exists, but payment is not confirmed
        state = lambda: self.req(self.billing, 'get', '/api/billing/referrals').json()['rows'][0]['state']
        self.assertEqual(state(), 'pending')
        self.req(self.owner, 'put', '/api/billing/referrals', {'amount': 50, 'trigger': 'signup'})
        self.assertEqual(state(), 'earned')
        self.req(self.owner, 'put', '/api/billing/referrals', {'amount': 50, 'trigger': 'filed'})
        self.assertEqual(state(), 'pending')
        case.status = CaseStatus.FILED
        case.save()
        self.assertEqual(state(), 'earned')
        self.assertEqual(self.req(self.owner, 'put', '/api/billing/referrals', {'amount': 50, 'trigger': 'whenever'}).status_code, 400)
        # leaving the trigger out keeps what is saved
        self.req(self.billing, 'put', '/api/billing/referrals', {'amount': 40})
        self.assertEqual(self.snap()['rule']['trigger'], 'filed')

    def test_monthly_cap_limits_what_is_paid_and_the_rest_waits(self):
        for n in (1, 2, 3):
            self.friend(n)
        self.req(self.owner, 'put', '/api/billing/referrals', {'amount': 50, 'cap': 100})
        pay = lambda: self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id})
        r = pay()
        self.assertEqual((r.status_code, r.json()['paid'], r.json()['count']), (200, 100.0, 2))  # only two fit under $100
        r = pay()
        self.assertEqual(r.status_code, 400)
        self.assertIn('monthly cap', r.json()['detail'])
        rows = self.req(self.billing, 'get', '/api/billing/referrals').json()['rows']
        self.assertEqual(sorted(x['state'] for x in rows), ['earned', 'paid', 'paid'])
        # next month the cap resets
        Referral.objects.filter(paid_at__isnull=False).update(paid_at=timezone.now() - timedelta(days=40))
        self.assertEqual(pay().json()['paid'], 50.0)
        mail.outbox.clear()
