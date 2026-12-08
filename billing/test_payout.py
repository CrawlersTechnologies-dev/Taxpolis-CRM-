from accounts.models import Profile, Role
from audit.models import AuditEntry

from .models import PayoutMethod
from leads.models import LeadSource

from . import test_rules
from .tests import BillingTestCase, issue_token


class PayoutMethodTests(BillingTestCase):
    """The client chooses where referral rewards go (Zelle, PayPal, or a bank transfer by last 4 digits only); Billing sees it and it is kept on each payment."""

    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        self.source = LeadSource.objects.get(prefix='MT')
        self.kavita = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='Kavita Sharma', status='active')

    req, friend = test_rules.ReferralModelTests.req, test_rules.ReferralModelTests.friend

    def portal(self, method='get', body=None):
        return getattr(self.client, method)('/api/portal/referrals' + ('/payout' if method == 'put' else ''), body or {}, format='json',
                                            HTTP_AUTHORIZATION='Bearer ' + issue_token(self.kavita, aal='aal1')[0])

    def test_the_client_adds_and_changes_it(self):
        self.assertIsNone(self.portal().json()['payout'])
        r = self.portal('put', {'method': 'Zelle', 'detail': 'Kavita@Example.com'})
        self.assertEqual((r.status_code, r.json()['method'], r.json()['detail']), (200, 'Zelle', 'kavita@example.com'))
        self.assertEqual(self.portal('put', {'method': 'Bank transfer (US)', 'detail': '4321'}).json()['detail'], '•••• 4321')
        self.assertEqual(PayoutMethod.objects.count(), 1)
        self.assertEqual(self.portal().json()['payout']['method'], 'Bank transfer (US)')
        self.assertEqual(AuditEntry.objects.filter(action='portal.payout_method').count(), 2)

    def test_no_full_bank_numbers_ssns_or_nonsense(self):
        for body in ({'method': 'Bank transfer (US)', 'detail': '000123456789'}, {'method': 'Bank transfer (US)', 'detail': 'abcd'},
                     {'method': 'Zelle', 'detail': '123-45-6789'}, {'method': 'PayPal', 'detail': '2145550100'}, {'method': 'Venmo', 'detail': 'a@b.co'},
                     {'method': 'Zelle', 'detail': ''}):
            self.assertEqual(self.portal('put', body).status_code, 400, body)
        self.assertFalse(PayoutMethod.objects.exists())
        self.assertEqual(self.portal('put', {'method': 'Zelle', 'detail': '(214) 555-0100'}).status_code, 200)

    def test_only_clients(self):
        r = self.req(self.billing, 'put', '/api/portal/referrals/payout', {'method': 'Zelle', 'detail': 'a@b.co'})
        self.assertEqual(r.status_code, 403)

    def test_billing_sees_it_and_the_payment_keeps_the_method_in_the_history(self):
        for n in range(1, 7):
            self.friend(n)
        self.assertEqual(self.req(self.billing, 'get', '/api/billing/referrals').json()['by_referrer'][0]['payout'], '')
        self.portal('put', {'method': 'PayPal', 'detail': 'kavita@example.com'})
        self.assertEqual(self.req(self.billing, 'get', '/api/billing/referrals').json()['by_referrer'][0]['payout'], 'PayPal · kavita@example.com')
        r = self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id})
        self.assertEqual((r.json()['method'], r.json()['paid']), ('PayPal', 40.0))
        h = self.portal().json()['payouts']
        self.assertEqual([(p['count'], p['method'], p['amount']) for p in h], [(1, 'PayPal', 40.0)])
