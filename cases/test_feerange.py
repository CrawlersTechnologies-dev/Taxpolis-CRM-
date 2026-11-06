from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import Case, CaseQuote


class FeeRangeTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        self.support = mk('sam@firm.test', Role.SUPPORT, 'Sam')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2401', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        self.case.review_cpa = self.cpa
        self.case.status = 'cpa_review'
        self.case.file_no = 'TP-0800'
        self.case.save()

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def quote(self, **extra):
        body = {'lines': [{'svc': 'Federal 1040', 'amt': 200}, {'svc': 'State', 'amt': 100}], 'note': 'ok', **extra}
        return self.call(self.cpa, 'post', f'/api/cases/{self.case.case_id}/quote', body)

    def test_the_cpa_sets_a_range_and_last_years_fee(self):
        r = self.quote(fee_min=250, fee_max=350, last_fee=280)
        self.assertEqual(r.status_code, 200, r.content)
        q = r.json()['quote']
        self.assertEqual((q['total'], q['feeMin'], q['feeMax'], q['lastFee']), (300.0, 250.0, 350.0, 280.0))
        self.assertEqual(r.json()['prevFee'], {'amt': 280.0, 'src': 'noted by CPA'})

    def test_a_range_is_optional(self):
        q = self.quote().json()['quote']
        self.assertEqual((q['feeMin'], q['feeMax']), (None, None))

    def test_bad_ranges_are_refused(self):
        for extra, part in (({'fee_min': 400, 'fee_max': 300}, 'more than'), ({'fee_min': 350}, 'below the minimum'), ({'fee_max': 250}, 'above the maximum'),
                            ({'fee_min': -5}, 'valid minimum'), ({'fee_max': 'lots'}, 'valid maximum'), ({'fee_max': 0}, 'valid maximum')):
            r = self.quote(**extra)
            self.assertEqual(r.status_code, 400, extra)
            self.assertIn(part, r.json()['detail'])
        self.assertFalse(CaseQuote.objects.exists())

    def test_billing_cannot_discount_below_the_minimum_even_by_calling_the_api(self):
        self.quote(fee_min=250, fee_max=350)
        url = f'/api/cases/{self.case.case_id}/invoice'
        r = self.call(self.billing, 'post', url, {'discount': 60, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('below the minimum fee $250.00', r.json()['detail'])
        self.assertIn('$50.00', r.json()['detail'])  # the most that can come off
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'billing')
        self.assertEqual(self.call(self.billing, 'post', url, {'discount': 50, 'channel': 'Email + portal'}).status_code, 200)  # exactly at the floor is fine

    def test_no_range_means_no_floor(self):
        self.quote()
        r = self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/invoice', {'discount': 150, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 200, r.content)

    def test_who_sees_the_range(self):
        self.quote(fee_min=250, fee_max=350)
        get = lambda who: self.call(who, 'get', f'/api/cases/{self.case.case_id}')
        for who in (self.agent, self.billing, self.cpa, self.owner):
            q = get(who).json()['quote']
            self.assertEqual((q['feeMin'], q['feeMax']), (250.0, 350.0), who.role)
        self.case.status = 'billing'
        self.case.save()
        self.assertEqual(get(self.process).json()['quote']['feeMin'], None)

    def test_the_range_stays_visible_when_fee_amounts_are_hidden(self):
        self.quote(fee_min=250, fee_max=350)
        q = self.call(self.agent, 'get', f'/api/cases/{self.case.case_id}').json()  # agents see no fee amounts by default
        self.assertTrue(q['feeHidden'])
        self.assertEqual((q['quote']['total'], q['quote']['feeMin'], q['quote']['feeMax']), (None, 250.0, 350.0))
